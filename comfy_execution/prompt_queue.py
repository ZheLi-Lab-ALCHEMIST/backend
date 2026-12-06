"""The native prompt queue and its execution history."""

import copy
import heapq
import logging
import threading
from typing import List, Literal, NamedTuple, Optional


SENSITIVE_EXTRA_DATA_KEYS = ("auth_token_comfy_org", "api_key_comfy_org")
MAXIMUM_HISTORY_SIZE = 10000


class PromptQueue:
    def __init__(self, server):
        self.server = server
        self.mutex = threading.RLock()
        self.not_empty = threading.Condition(self.mutex)
        self.task_counter = 0
        self.queue = []
        self.currently_running = {}
        self.workbench_sidecars = {}
        self.history = {}
        self._terminal_listeners = {}
        self._cancelled_prompts = {}
        self.flags = {}

    def observe_prompt_terminal(self, prompt_id, listener):
        """Atomically read a settled native result or subscribe once for its publication."""
        with self.mutex:
            result = self.history.get(prompt_id) or self._cancelled_prompts.get(prompt_id)
            if result is None:
                self._terminal_listeners.setdefault(prompt_id, set()).add(listener)

        def unsubscribe():
            with self.mutex:
                listeners = self._terminal_listeners.get(prompt_id)
                if listeners is not None:
                    listeners.discard(listener)
                    if not listeners:
                        self._terminal_listeners.pop(prompt_id)

        return result, unsubscribe

    @staticmethod
    def _notify_prompt_terminal(prompt_id, result, listeners):
        for listener in listeners:
            try:
                listener(result)
            except Exception:
                logging.exception("Native prompt terminal observer failed for %s", prompt_id)

    def _settle_removed_prompt(self, item):
        prompt_id = item[1]
        sidecar = self.workbench_sidecars.pop(prompt_id, None)
        workflow = sidecar.context["workflow"] if sidecar is not None else None
        result = {
            "status": {"status_str": "cancelled", "messages": []},
            "client_id": item[3].get("client_id"),
            "execution_node_statuses": dict.fromkeys(map(str, item[2]), "not_executed"),
        }
        if "alchem_agent_dispatch" in item[3]:
            result["alchem_agent_dispatch"] = item[3]["alchem_agent_dispatch"]
        if workflow is not None:
            result["workbench_execution"] = {key: workflow[key] for key in
                                             ("project_instance_id", "context_revision", "workflow_id")}
        if len(self._cancelled_prompts) >= MAXIMUM_HISTORY_SIZE:
            self._cancelled_prompts.pop(next(iter(self._cancelled_prompts)))
        self._cancelled_prompts[prompt_id] = result
        return sidecar, result, self._terminal_listeners.pop(prompt_id, ())

    def put(self, item):
        with self.mutex:
            heapq.heappush(self.queue, item)
            self.server.queue_updated()
            self.not_empty.notify()

    def put_with_workbench_sidecar(self, item, sidecar):
        prompt_id = item[1]
        with self.mutex:
            if prompt_id in self.workbench_sidecars:
                raise RuntimeError("Workbench prompt sidecar already exists")
            self.workbench_sidecars[prompt_id] = sidecar
            inserted = False
            try:
                heapq.heappush(self.queue, item)
                inserted = True
                sidecar.queue_committed()
                self.server.queue_updated()
                self.not_empty.notify()
            except Exception:
                if inserted:
                    for index, queued_item in enumerate(self.queue):
                        if queued_item is item:
                            self.queue.pop(index)
                            heapq.heapify(self.queue)
                            break
                self.workbench_sidecars.pop(prompt_id, None)
                sidecar.terminalize("queue_insertion_rollback")
                raise

    def get(self, timeout=None):
        with self.not_empty:
            while len(self.queue) == 0:
                self.not_empty.wait(timeout=timeout)
                if timeout is not None and len(self.queue) == 0:
                    return None
            item = heapq.heappop(self.queue)
            sidecar = self.workbench_sidecars.get(item[1])
            if sidecar is not None:
                try:
                    sidecar.mark_running()
                except Exception:
                    heapq.heappush(self.queue, item)
                    raise
            i = self.task_counter
            self.currently_running[i] = copy.deepcopy(item)
            self.task_counter += 1
            self.server.queue_updated()
            return (item, i)

    class ExecutionStatus(NamedTuple):
        status_str: Literal['success', 'error']
        completed: bool
        messages: List[str]

    def task_done(self, item_id, history_result,
                  status: Optional['PromptQueue.ExecutionStatus']):
        with self.mutex:
            prompt = self.currently_running.pop(item_id)
            prompt_id = prompt[1]
            sidecar = self.workbench_sidecars.pop(prompt_id, None)
            try:
                if len(self.history) > MAXIMUM_HISTORY_SIZE:
                    self.history.pop(next(iter(self.history)))

                status_dict: Optional[dict] = None
                if status is not None:
                    status_dict = copy.deepcopy(status._asdict())

                # Remove sensitive data from extra_data before storing in history
                for sensitive_val in SENSITIVE_EXTRA_DATA_KEYS:
                    if sensitive_val in prompt[3]:
                        prompt[3].pop(sensitive_val)

                result = self.history[prompt_id] = {
                    "prompt": prompt,
                    "outputs": {},
                    'status': status_dict,
                }
                result.update(history_result)
                self.server.queue_updated()
            finally:
                if sidecar is not None:
                    reason = "execution_success" if status and status.completed else "execution_fault"
                    sidecar.terminalize(reason)
            listeners = self._terminal_listeners.pop(prompt_id, ())
        self._notify_prompt_terminal(prompt_id, result, listeners)

    # Note: slow
    def get_current_queue(self):
        with self.mutex:
            out = []
            for x in self.currently_running.values():
                out += [x]
            return (out, copy.deepcopy(self.queue))

    # read-safe as long as queue items are immutable
    def get_current_queue_volatile(self):
        with self.mutex:
            running = [x for x in self.currently_running.values()]
            queued = copy.copy(self.queue)
            return (running, queued)

    def get_tasks_remaining(self):
        with self.mutex:
            return len(self.queue) + len(self.currently_running)

    def wipe_queue(self):
        removed = []
        with self.mutex:
            queued = self.queue
            self.queue = []
            for item in queued:
                sidecar, result, listeners = self._settle_removed_prompt(item)
                if sidecar is not None:
                    sidecar.terminalize("queue_wiped")
                removed.append((item[1], result, listeners))
            self.server.queue_updated()
        for settlement in removed:
            self._notify_prompt_terminal(*settlement)

    def delete_queue_item(self, function):
        with self.mutex:
            for x in range(len(self.queue)):
                if function(self.queue[x]):
                    item = self.queue.pop(x)
                    heapq.heapify(self.queue)
                    sidecar, result, listeners = self._settle_removed_prompt(item)
                    if sidecar is not None:
                        sidecar.terminalize("queue_deleted")
                    self.server.queue_updated()
                    break
            else:
                return False
        self._notify_prompt_terminal(item[1], result, listeners)
        return True

    def interrupt_running(self, prompt_id, interrupt_callback):
        with self.mutex:
            affected = [
                item for item in self.currently_running.values()
                if prompt_id is None or item[1] == prompt_id
            ]
            if prompt_id is not None and not affected:
                return False
            for item in affected:
                sidecar = self.workbench_sidecars.get(item[1])
                if sidecar is not None:
                    sidecar.mark_cancelled()
            interrupt_callback()
            return True

    def get_workbench_sidecar(self, prompt_id):
        with self.mutex:
            return self.workbench_sidecars.get(prompt_id)

    def get_history(self, prompt_id=None, max_items=None, offset=-1, map_function=None):
        with self.mutex:
            if prompt_id is None:
                out = {}
                i = 0
                if offset < 0 and max_items is not None:
                    offset = len(self.history) - max_items
                for k in self.history:
                    if i >= offset:
                        p = self.history[k]
                        if map_function is not None:
                            p = map_function(p)
                        out[k] = p
                        if max_items is not None and len(out) >= max_items:
                            break
                    i += 1
                return out
            elif prompt_id in self.history:
                p = self.history[prompt_id]
                if map_function is None:
                    p = copy.deepcopy(p)
                else:
                    p = map_function(p)
                return {prompt_id: p}
            else:
                return {}

    def wipe_history(self):
        with self.mutex:
            self.history = {}

    def delete_history_item(self, id_to_delete):
        with self.mutex:
            self.history.pop(id_to_delete, None)

    def set_flag(self, name, data):
        with self.mutex:
            self.flags[name] = data
            self.not_empty.notify()

    def get_flags(self, reset=True):
        with self.mutex:
            if reset:
                ret = self.flags
                self.flags = {}
                return ret
            else:
                return self.flags.copy()
