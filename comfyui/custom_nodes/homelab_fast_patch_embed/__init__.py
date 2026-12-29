"""Make the Qwen3-VL picture reader fast on AMD (Qwen edits, MiniMax edits).

1. Patch embed. ComfyUI disables cudnn/MIOpen on AMD, and the native Conv3d path then takes
about 32 s for the 9216 patches of one 1536 px picture, twice per Qwen image
edit. The convolution's kernel equals its stride and every patch is its own
batch item, so it is a plain matrix multiply (0.001 s, same result to fp16
rounding).

2. Attention. The vision blocks ask for the "small input" method, plain SDPA,
which needs 6.5 GiB of scratch memory at this size next to a 9 GB model. The
sub-quadratic method gives the same result, is faster and needs 2.4 GiB.

3. The Qwen 2.1 edit node reads the same pictures twice, for the prompt and for
the negative prompt. The second read reuses the first one's result, only while
that node is running.

Drop this once ComfyUI does these itself.
"""

import torch

import comfy.ops
import nodes
import comfy.text_encoders.qwen35 as qwen35
from comfy.ldm.modules.attention import attention_sub_quad


def _forward(self, x):
    weight_in = self.proj.weight.shape[1:]  # (channels, t, h, w)
    x = x.reshape(-1, weight_in.numel())
    with comfy.ops.CastBiasWeightContext(self.proj, x, offloadable=True) as (weight, bias):
        return torch.nn.functional.linear(x, weight.flatten(1), bias)


qwen35.Qwen35VisionPatchEmbed.forward = _forward

_attention_for_device = qwen35.optimized_attention_for_device


def _pick_attention(device, mask=False, small_input=False):
    if small_input and not mask:
        return attention_sub_quad
    return _attention_for_device(device, mask=mask, small_input=small_input)


qwen35.optimized_attention_for_device = _pick_attention

_seen = None  # pictures read so far, only while the edit node runs
_read_pictures = qwen35.Qwen35VisionModel.forward


def _read_pictures_once(self, x, grid_thw, premerge=None):
    if _seen is None or premerge is not None:
        return _read_pictures(self, x, grid_thw, premerge)
    for model, pixels, grid, result in _seen:
        if model is self and torch.equal(pixels, x) and torch.equal(grid, grid_thw):
            return result
    result = _read_pictures(self, x, grid_thw, premerge)
    _seen.append((self, x, grid_thw, result))
    return result


qwen35.Qwen35VisionModel.forward = _read_pictures_once

# the registered class: importing comfy_extras.nodes_qwen would load a second copy
_edit_node = nodes.NODE_CLASS_MAPPINGS["TextEncodeQwenImage21"]
_encode = _edit_node.execute.__func__


def _encode_reusing_pictures(cls, *args, **kwargs):
    global _seen
    _seen = []
    try:
        return _encode(cls, *args, **kwargs)
    finally:
        _seen = None


_edit_node.execute = classmethod(_encode_reusing_pictures)

NODE_CLASS_MAPPINGS = {}
