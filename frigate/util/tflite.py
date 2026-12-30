"""Check a TFLite file before this process loads it."""

import subprocess
import sys

# a cut file ends the process with a segmentation fault when it is loaded or
# used, which nothing can catch. So a child process does both first
_CHECK = """
import sys
import numpy as np
try:
    from tflite_runtime.interpreter import Interpreter
except ModuleNotFoundError:
    from ai_edge_litert.interpreter import Interpreter
interpreter = Interpreter(model_path=sys.argv[1], num_threads=2)
interpreter.allocate_tensors()
for tensor in interpreter.get_input_details():
    interpreter.set_tensor(
        tensor["index"], np.zeros(tensor["shape"], tensor["dtype"])
    )
interpreter.invoke()
"""

CHECK_TIMEOUT = 120


def check_tflite_model(path: str) -> None:
    """Raise ValueError when the file cannot be loaded and run."""
    try:
        result = subprocess.run(
            [sys.executable, "-c", _CHECK, path],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=CHECK_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        raise ValueError("the model does not finish a test run") from e

    if result.returncode == 0:
        return

    if result.returncode < 0:
        raise ValueError(f"loading it ends with signal {-result.returncode}")

    lines = result.stderr.decode(errors="replace").strip().splitlines()
    raise ValueError(lines[-1] if lines else "the model does not load")
