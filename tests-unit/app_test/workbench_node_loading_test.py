import asyncio
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("init_custom_nodes", [True, False])
def test_workbench_loads_shared_nodes_through_host_loader(monkeypatch, tmp_path, init_custom_nodes):
    calls = []
    shared = {"LoadImage": object(), "SaveImage": object(), "PreviewImage": object()}
    core = {**shared, "KSampler": object(), "CheckpointLoaderSimple": object()}
    names = {key: key for key in core}

    async def init_public_apis():
        calls.append("public")
        assert "KSampler" in core

    async def load_custom_node(source, *, module_parent):
        assert module_parent == "comfy_extras"
        assert Path(source).parent == tmp_path / "comfy_extras"
        assert core == shared
        calls.append(Path(source).name)
        return True

    async def init_external_custom_nodes():
        calls.append("external")
        assert core == shared
        core["ScientificExample"] = object()

    native = SimpleNamespace(
        __file__=str(tmp_path / "nodes.py"),
        NODE_CLASS_MAPPINGS=core,
        NODE_DISPLAY_NAME_MAPPINGS=names,
        init_public_apis=init_public_apis,
        load_custom_node=load_custom_node,
        init_external_custom_nodes=init_external_custom_nodes,
    )
    monkeypatch.setitem(sys.modules, "nodes", native)
    load = runpy.run_module("app.workbench_node_loading")["init_workbench_nodes"]

    asyncio.run(load(init_custom_nodes=init_custom_nodes))

    expected = ["public", "nodes_primitive.py", "nodes_preview_any.py", "nodes_string.py"]
    if init_custom_nodes:
        expected.append("external")
        assert "ScientificExample" in core
    else:
        assert core == shared
    assert calls == expected
    assert names == {key: key for key in shared}
