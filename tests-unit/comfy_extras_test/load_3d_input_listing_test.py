import importlib.util
import sys
from types import ModuleType

import pytest

import folder_paths


@pytest.fixture(params=[
    ("Load3D", ["3d/A.GLB", "3d/nested/a.obj", "3d/nested/b.gltf", "3d/nested/c.stl", "3d/z.FBX"]),
    ("Load3DAnimation", ["3d/A.GLB", "3d/nested/b.gltf", "3d/z.FBX"]),
])
def loader(request, monkeypatch):
    spec = importlib.util.find_spec("comfy_extras.nodes_load_3d")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Node execution dependencies are unnecessary for the metadata listing.
    with monkeypatch.context() as import_scope:
        import_scope.setitem(sys.modules, "nodes", ModuleType("nodes"))
        video_input = ModuleType("comfy_api.input_impl")
        video_input.VideoFromFile = object
        import_scope.setitem(sys.modules, video_input.__name__, video_input)
        spec.loader.exec_module(module)
    name, expected = request.param
    return getattr(module, name), expected


def test_listing_missing_subdirectory_does_not_create_it(tmp_path, monkeypatch, loader):
    monkeypatch.setattr(folder_paths, "get_input_directory", lambda: str(tmp_path))
    node, _ = loader

    assert node.INPUT_TYPES()["required"]["model_file"] == ([], {"file_upload": True})
    assert not (tmp_path / "3d").exists()


def test_listing_keeps_relative_names_sort_and_extension_filters(tmp_path, monkeypatch, loader):
    monkeypatch.setattr(folder_paths, "get_input_directory", lambda: str(tmp_path))
    node, expected = loader
    (tmp_path / "3d/nested").mkdir(parents=True)
    names = ("3d/z.FBX", "3d/nested/c.stl", "3d/nested/a.obj", "3d/A.GLB",
             "3d/nested/b.gltf", "3d/nested/ignored.txt", "outside.glb")
    for name in names:
        (tmp_path / name).write_bytes(name.encode())

    assert node.INPUT_TYPES()["required"]["model_file"] == (expected, {"file_upload": True})
    assert {file.relative_to(tmp_path).as_posix(): file.read_bytes()
            for file in tmp_path.rglob("*") if file.is_file()} == {name: name.encode() for name in names}
