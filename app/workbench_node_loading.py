"""Select built-in registrations for an ALCHEMIST Workbench host."""

import logging
from pathlib import Path

import nodes


# Scientific plugins can still read, publish and preview images as data.
_SHARED_CORE = {"LoadImage", "SaveImage", "PreviewImage"}
_SHARED_EXTRAS = ("nodes_primitive.py", "nodes_preview_any.py", "nodes_string.py")


async def init_workbench_nodes(*, init_custom_nodes: bool) -> None:
    await nodes.init_public_apis()
    for name in nodes.NODE_CLASS_MAPPINGS.keys() - _SHARED_CORE:
        del nodes.NODE_CLASS_MAPPINGS[name]
        nodes.NODE_DISPLAY_NAME_MAPPINGS.pop(name, None)

    extras = Path(nodes.__file__).resolve().with_name("comfy_extras")
    for filename in _SHARED_EXTRAS:
        if not await nodes.load_custom_node(str(extras / filename), module_parent="comfy_extras"):
            logging.warning("Could not load Workbench shared nodes from %s", filename)

    if init_custom_nodes:
        await nodes.init_external_custom_nodes()
    else:
        logging.info("Skipping loading of custom nodes")
