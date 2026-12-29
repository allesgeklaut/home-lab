"""Offline H3 route regression tests: no MCP SDK, GPU or HTTP.

Exercises the MiniMax H3 graph builders against the real templates in
../webui/workflows/, including the two guards that keep the recipe stable on
this host: the 32B encoder keeps the default device (GPU with Dynamic VRAM),
and no template may reference the deleted int8_convrot model files.
"""

import ast
import json
import os
from pathlib import Path
import random
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import urllib.parse
import uuid

ROOT = Path(__file__).resolve().parent
WORKFLOWS = ROOT.parent / "webui" / "workflows"

H3_TEMPLATES = ("h3_t2i_api.json", "h3_edit_api.json",
                "h3_t2v_api.json", "h3_i2v_api.json")
DELETED_MODELS = (
    "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
    "minimax_h3_image_pruned_int8_convrot.safetensors",
    "qwen3.5_9b_w4a8_gptq.safetensors",
)


def builders():
    tree = ast.parse((ROOT / "server.py").read_text())
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    for node in functions:
        node.decorator_list = []
    namespace = {
        "os": os, "json": json, "uuid": uuid, "random": random,
        "urllib": urllib,
        "Image": lambda **kwargs: SimpleNamespace(**kwargs),
        "INLINE_IMAGE_BYTES": 700_000,
        "VIDEO_PREFIX": "mcp-video",
        "OUTPUT_DIR": "/output", "OUTPUT_HOST_DIR": "/host/output",
        "INPUT_DIR": "/input", "INPUT_HOST_DIR": "/host/input",
        "PUBLIC_URL": "http://media:8189",
        "_VIDEO_LOCK": threading.Lock(),
        "H3_T2I_WORKFLOW": str(WORKFLOWS / "h3_t2i_api.json"),
        "H3_EDIT_WORKFLOW": str(WORKFLOWS / "h3_edit_api.json"),
        "H3_T2V_WORKFLOW": str(WORKFLOWS / "h3_t2v_api.json"),
        "H3_I2V_WORKFLOW": str(WORKFLOWS / "h3_i2v_api.json"),
    }
    exec(compile(ast.Module(body=functions, type_ignores=[]),
                 str(ROOT / "server.py"), "exec"), namespace)
    return namespace


def assert_links_resolve(test, graph):
    for node in graph.values():
        for value in node["inputs"].values():
            if isinstance(value, list) and len(value) == 2:
                test.assertIn(value[0], graph)


class TemplateTests(unittest.TestCase):
    def test_templates_reference_kept_models_only(self):
        for name in H3_TEMPLATES:
            with self.subTest(template=name):
                raw = (WORKFLOWS / name).read_text()
                for deleted in DELETED_MODELS:
                    self.assertNotIn(deleted, raw)

    def test_encoder_is_not_pinned_to_cpu(self):
        for name in H3_TEMPLATES:
            with self.subTest(template=name):
                graph = json.loads((WORKFLOWS / name).read_text())
                loaders = [n for n in graph.values()
                           if n["class_type"] == "CLIPLoader"]
                self.assertEqual(len(loaders), 1)
                self.assertEqual(loaders[0]["inputs"]["clip_name"],
                                 "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors")
                self.assertEqual(loaders[0]["inputs"]["device"], "default")

    def test_video_templates_have_poster_and_audio(self):
        for name in ("h3_t2v_api.json", "h3_i2v_api.json"):
            with self.subTest(template=name):
                graph = json.loads((WORKFLOWS / name).read_text())
                classes = {n["class_type"] for n in graph.values()}
                self.assertIn("VAEDecodeAudio", classes)
                self.assertIn("CreateVideo", classes)
                self.assertIn("SaveVideo", classes)
                self.assertIn("ImageFromBatch", classes)  # poster frame


class GraphBuilderTests(unittest.TestCase):
    def setUp(self):
        self.ns = builders()

    def test_t2i_graph_patches(self):
        graph = self.ns["_h3_graph"](
            self.ns["H3_T2I_WORKFLOW"], "a corgi", 42, width=2048, height=1024)
        assert_links_resolve(self, graph)
        cond = next(n for n in graph.values()
                    if n["class_type"] == "MiniMaxH3ImageConditioning")
        self.assertEqual(cond["inputs"]["prompt"], "a corgi")
        self.assertEqual(cond["inputs"]["width"], 2048)
        self.assertEqual(cond["inputs"]["height"], 1024)
        sampler = next(n for n in graph.values() if n["class_type"] == "KSampler")
        self.assertEqual(sampler["inputs"]["seed"], 42)
        self.assertEqual(sampler["inputs"]["steps"], 6)
        self.assertNotIn("RandomNoise", {n["class_type"] for n in graph.values()})

    def test_edit_graph_patches_image_only(self):
        graph = self.ns["_h3_graph"](
            self.ns["H3_EDIT_WORKFLOW"], "Edit <Picture 1>: add headphones", 7,
            image_name="uploaded.png")
        assert_links_resolve(self, graph)
        load = next(n for n in graph.values() if n["class_type"] == "LoadImage")
        self.assertEqual(load["inputs"]["image"], "uploaded.png")
        cond = next(n for n in graph.values()
                    if n["class_type"] == "MiniMaxH3ImageConditioning")
        self.assertEqual(cond["inputs"]["width"], 0)  # follows image_1
        self.assertEqual(cond["inputs"]["height"], 0)
        # edited at about 4 MP: smaller canvases come out oversaturated
        self.assertEqual(cond["inputs"]["images.image_1"], ["10", 0])
        self.assertEqual(graph["10"]["inputs"]["megapixels"], 4.0)

    def test_t2v_graph_patches(self):
        graph = self.ns["_h3_graph"](
            self.ns["H3_T2V_WORKFLOW"], "a corgi video", 99,
            width=1344, height=768, frames=192)
        assert_links_resolve(self, graph)
        cond = next(n for n in graph.values()
                    if n["class_type"] == "MiniMaxH3ImageToVideo")
        self.assertEqual(cond["inputs"]["prompt"], "a corgi video")
        self.assertEqual(cond["inputs"]["width"], 1344)
        self.assertEqual(cond["inputs"]["height"], 768)
        self.assertEqual(cond["inputs"]["length"], 192)
        self.assertNotIn("first_frame", cond["inputs"])
        noise = next(n for n in graph.values() if n["class_type"] == "RandomNoise")
        self.assertEqual(noise["inputs"]["noise_seed"], 99)

    def test_i2v_graph_patches_first_frame(self):
        graph = self.ns["_h3_graph"](
            self.ns["H3_I2V_WORKFLOW"], "animate it", 5,
            image_name="first.png", width=1344, height=768, frames=120)
        assert_links_resolve(self, graph)
        cond = next(n for n in graph.values()
                    if n["class_type"] == "MiniMaxH3ImageToVideo")
        self.assertEqual(cond["inputs"]["first_frame"], ["16", 0])
        load = next(n for n in graph.values() if n["class_type"] == "LoadImage")
        self.assertEqual(load["inputs"]["image"], "first.png")

    def test_video_frames_rounding(self):
        frames = self.ns["_h3_video_frames"]
        self.assertEqual(frames(8.0), 192)
        self.assertEqual(frames(5.0), 120)
        self.assertEqual(frames(1.0), 24)
        self.assertEqual(frames(8.5), 192)  # capped
        self.assertEqual(frames(0.2), 24)  # floored

    def test_video_dimensions_validation(self):
        dims = self.ns["_h3_video_dimensions"]
        self.assertEqual(dims(1344, 768), (1344, 768))
        self.assertEqual(dims(768, 1344), (768, 1344))  # portrait is fine
        for bad in ((1408, 768), (1024, 1024), (1345, 768), (384, 352)):
            with self.subTest(bad=bad):
                with self.assertRaises(RuntimeError):
                    dims(*bad)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.ns = builders()

    def test_run_video_patches_prefixes_and_collects(self):
        ns = self.ns
        captured = {}

        def submit(graph, timeout_s=None):
            captured["graph"] = graph
            captured["timeout"] = timeout_s
            return {
                "outputs": {
                    # SaveVideo serializes under "images" on the pinned build
                    # (comfy_api PreviewVideo.as_dict), same as the LTX path.
                    "15": {"images": [{"filename": "clip.mp4",
                                       "subfolder": "mcp-video/h3"}]},
                    "41": {"images": [{"filename": "poster.png",
                                       "subfolder": "mcp-video/h3"}]},
                }
            }

        ns["_submit_and_wait"] = submit
        ns["_upload_image_file"] = Mock(return_value="first.png")
        text = ns["_h3_run_video"](
            ns["H3_I2V_WORKFLOW"], "animate it", 1344, 768, 120, 3, "i2v",
            image_path="/input/first.png")
        ns["_upload_image_file"].assert_called_once_with("/input/first.png")
        graph = captured["graph"]
        save = next(n for n in graph.values() if n["class_type"] == "SaveVideo")
        poster = next(n for n in graph.values() if n["class_type"] == "SaveImage")
        self.assertTrue(save["inputs"]["filename_prefix"].startswith("mcp-video/h3/"))
        self.assertTrue(save["inputs"]["filename_prefix"].endswith("_i2v"))
        self.assertTrue(poster["inputs"]["filename_prefix"].endswith("_i2v_poster"))
        assert_links_resolve(self, graph)
        # The formatted result reports the video host path; the poster line is
        # only added when that file exists locally (it cannot in this test).
        self.assertIn("/host/output/mcp-video/h3/clip.mp4", text)
        self.assertIn("MiniMax H3 i2v 1344x768, 120 frames", text)
        # H3 video renders exceed the shared 900 s budget by design, so the
        # runner must pass an extended per-call deadline (or the timeout
        # handler would interrupt the render mid-flight).
        self.assertEqual(captured["timeout"], 2400)

    def test_video_result_with_poster(self):
        ns = self.ns
        entry = {"outputs": {
            "15": {"images": [{"filename": "clip.mp4", "subfolder": "h3"}]},
            "41": {"images": [{"filename": "poster.png", "subfolder": "h3"}]},
        }}
        result = ns["_h3_video_result"](entry, "15", "41", "note")
        self.assertEqual(result["poster"], "/output/h3/poster.png")
        self.assertEqual(result["poster_host"], "/host/output/h3/poster.png")

    def test_video_result_without_poster(self):
        ns = self.ns
        entry = {"outputs": {"15": {"images": [
            {"filename": "clip.mp4", "subfolder": ""}]}}}
        result = ns["_h3_video_result"](entry, "15", "41", "note text")
        self.assertEqual(result["video"], "/output/clip.mp4")
        self.assertEqual(result["video_host"], "/host/output/clip.mp4")
        self.assertIsNone(result["poster"])
        self.assertIn("/view?", result["video_url"])

    def test_video_result_raises_without_video(self):
        with self.assertRaises(RuntimeError):
            self.ns["_h3_video_result"]({"outputs": {}}, "15", "41", "note")


class ToolTests(unittest.TestCase):
    """Tool-level validation and success paths (decorators stripped)."""

    def setUp(self):
        self.ns = builders()

    def test_h3_image_size_validation(self):
        h3_image = self.ns["h3_image"]
        for kwargs in ({"width": 100}, {"width": 1024, "height": 0},
                       {"height": 1024}, {"width": 4160, "height": 4160},
                       {"width": 2048, "height": 2050}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(RuntimeError):
                    h3_image("prompt", **kwargs)

    def test_h3_image_success_paths(self):
        ns = self.ns
        captured = {}

        def submit(graph, timeout_s=None):
            captured["graph"] = graph
            captured["timeout"] = timeout_s
            return {"outputs": {"9": {"images": [
                {"filename": "img.png", "subfolder": "mcp-video/h3"}]}}}

        ns["_submit_and_wait"] = submit
        ns["_image_result"] = lambda images, note: [note, "inline"]
        result = ns["h3_image"]("a prompt", width=1024, height=1024, seed=1)
        self.assertEqual(result[1], "inline")
        self.assertIn("1024x1024", result[0])
        cond = next(n for n in captured["graph"].values()
                    if n["class_type"] == "MiniMaxH3ImageConditioning")
        self.assertEqual(cond["inputs"]["width"], 1024)
        self.assertIsNone(captured["timeout"])  # image stays on the shared budget
        result = ns["h3_image"]("a prompt", seed=2)
        self.assertIn("native 2048x2048", result[0])

    def test_h3_video_validation(self):
        h3_video = self.ns["h3_video"]
        for kwargs in ({"seconds": 0.5}, {"seconds": 9.0},
                       {"width": 1024, "height": 1024},
                       {"width": 1408, "height": 768},
                       {"width": 1345, "height": 768}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(RuntimeError):
                    h3_video("prompt", **kwargs)

    def test_h3_video_success_passes_extended_budget(self):
        ns = self.ns
        captured = {}

        def submit(graph, timeout_s=None):
            captured["timeout"] = timeout_s
            return {"outputs": {
                "15": {"images": [{"filename": "clip.mp4",
                                    "subfolder": "mcp-video/h3"}]},
                "41": {"images": [{"filename": "poster.png",
                                    "subfolder": "mcp-video/h3"}]},
            }}

        ns["_submit_and_wait"] = submit
        text = ns["h3_video"]("a corgi video", seconds=2.0, seed=1)
        self.assertEqual(captured["timeout"], 2400)
        self.assertIn("/host/output/mcp-video/h3/clip.mp4", text)
        self.assertIn("48 frames", text)

    def test_h3_i2v_validation(self):
        h3_i2v = self.ns["h3_i2v"]
        with self.assertRaises(RuntimeError):
            h3_i2v("/no/such/file.png", "prompt")
        real = str(ROOT / "test_h3.py")  # any existing local file
        for kwargs in ({"seconds": 0.5}, {"seconds": 9.0},
                       {"width": 1024, "height": 1024}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(RuntimeError):
                    h3_i2v(real, "prompt", **kwargs)


if __name__ == "__main__":
    unittest.main()
