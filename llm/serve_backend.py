"""Run mlx_lm's OpenAI-compatible server with Qwen4 MoE support patched in.

Usage: python serve_backend.py <model_path> <port>
mlx-lm releases up to 0.32.2 cannot load qwen4_moe; Unsloth's patch maps it onto mlx_lm.models.qwen4_exp
(present on mlx-lm main). Drop the patch once mlx-lm ships native qwen4_moe.
"""
import os
import sys

if os.environ.get("RIGHTHAND_MLX_EXTRA_PATH"):  # a folder with extra model code (e.g. mlx_qwen4_moe.py)
    sys.path.insert(0, os.environ["RIGHTHAND_MLX_EXTRA_PATH"])
try:
    from mlx_qwen4_moe import patch_qwen4_moe  # noqa: E402
except ImportError:  # no patch on this Mac: fine for every model mlx-lm can load by itself
    patch_qwen4_moe = None
if patch_qwen4_moe:
    patch_qwen4_moe()

import mlx.core as mx  # noqa: E402

# Keep the model's memory pinned. mlx_lm drops the wired limit to 0 after each generation, and macOS also lets
# pinned GPU memory lapse after about 10 idle seconds; on a busy Mac the idle 34 GB is then squeezed out and the
# next request stalls for a minute or more while it comes back. Two parts fix that: a floor on the wired limit
# (here) and a tiny request every few seconds from proxy.py, which renews the pin. The cost is that other apps
# get less memory. RIGHTHAND_PIN_GB=0 turns the floor off.
PIN_BYTES = int(float(os.environ.get("RIGHTHAND_PIN_GB", "40")) * 2**30)
if PIN_BYTES:
    _set_wired_limit = mx.set_wired_limit

    def _pinned(limit: int) -> int:
        return _set_wired_limit(max(int(limit), PIN_BYTES))

    mx.set_wired_limit = _pinned
    _set_wired_limit(PIN_BYTES)

from mlx_lm.server import main  # noqa: E402

model, port = sys.argv[1], sys.argv[2]
sys.argv = [
    "mlx_lm.server",
    "--model", model,
    "--host", "127.0.0.1",
    "--port", port,
    "--chat-template-args", os.environ.get("RIGHTHAND_TEMPLATE_ARGS", '{"enable_thinking": false}'),
    "--prompt-cache-bytes", os.environ.get("RIGHTHAND_PROMPT_CACHE", "4G"),  # cap remembered prompts; it grew to tens of GB
    "--log-level", "ERROR",
]
main()
