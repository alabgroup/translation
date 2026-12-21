"""Which GPU types will Modal actually start for this account?

    modal run scripts/modal_gpu_probe.py

Asks for a T4, an L4 and an A10G at once, each running nvidia-smi, and
reports which started within four minutes. A CPU container runs too, as a
control. Costs a few cents at most.
"""

import time

import modal

app = modal.App("passage-gpu-probe")
image = modal.Image.debian_slim()


def _probe():
    import subprocess
    try:
        return subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=30).stdout.strip()
    except FileNotFoundError:
        return "no GPU (CPU container)"


@app.function(image=image, timeout=120)
def cpu():
    return _probe()


@app.function(image=image, gpu="T4", timeout=120)
def t4():
    return _probe()


@app.function(image=image, gpu="L4", timeout=120)
def l4():
    return _probe()


@app.function(image=image, gpu="A10G", timeout=120)
def a10g():
    return _probe()


@app.local_entrypoint()
def main():
    began = time.time()
    calls = {name: fn.spawn() for name, fn in
             {"cpu": cpu, "T4": t4, "L4": l4, "A10G": a10g}.items()}
    results = {}
    while time.time() - began < 240 and len(results) < len(calls):
        for name, call in calls.items():
            if name in results:
                continue
            try:
                results[name] = f"started after {time.time() - began:.0f} s: {call.get(timeout=0)}"
                print(f"{name}: {results[name]}", flush=True)
            except TimeoutError:
                pass
            except Exception as error:
                results[name] = f"failed: {type(error).__name__}: {error}"
                print(f"{name}: {results[name]}", flush=True)
        time.sleep(5)
    for name, call in calls.items():
        if name not in results:
            print(f"{name}: NOT STARTED after 240 s", flush=True)
            call.cancel()
