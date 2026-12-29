"""Make the Qwen3-VL picture reader fast on AMD (Qwen edits, MiniMax edits).

1. Patch embed. ComfyUI disables cudnn/MIOpen on AMD, and the native Conv3d path then takes
about 32 s for the 9216 patches of one 1536 px picture, twice per Qwen image
edit. The convolution's kernel equals its stride and every patch is its own
batch item, so it is a plain matrix multiply (0.001 s, same result to fp16
rounding).

2. Attention. The vision blocks ask for the "small input" method, plain SDPA,
which needs 6.5 GiB of scratch memory at this size next to a 9 GB model. The
sub-quadratic method gives the same result, is faster and needs 2.4 GiB.

Drop this once ComfyUI does both itself.
"""

import torch

import comfy.ops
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

NODE_CLASS_MAPPINGS = {}
