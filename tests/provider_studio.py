"""Studio qualification checks shared by the two disposable hosts."""


def check_startup_help(page, control):
    """Inspect the current labels without changing startup, sharing, or Link."""
    page.keyboard.press("Control+,")
    control(page, r"run .*server .*login|start .*server .*login").wait_for(state="visible", timeout=15000)
    control(page, r"LM Link").wait_for(state="visible", timeout=15000)
    page.keyboard.press("Escape")
    control(page, r"^(?:Model Server|Developer(?: Mode)?)$").click(timeout=15000)
    control(page, r"^(?:Local )?Server Settings$").click(timeout=15000)
    for pattern in ("Serve on Local Network", "Require Authentication", "Just in Time Model Loading"):
        control(page, pattern).wait_for(state="visible", timeout=15000)
    page.keyboard.press("Escape")
    print("PASS Studio startup and serving labels", flush=True)


def check_idle(api, run, model):
    run("unload", model)
    status, inventory = api("/api/v1/models")
    assert status == 200
    candidate, = [entry for entry in inventory["models"] if entry.get("type") == "llm"]
    assert candidate["loaded_instances"] == []
    key = candidate["key"]
    status, reply = api("/v1/chat/completions", None, {
        "model": key, "messages": [{"role": "user", "content": "Say hello."}], "max_tokens": 24})
    assert status == 200 and reply["choices"][0]["message"]["content"].strip()
    status, inventory = api("/api/v1/models")
    assert status == 200
    current, = [entry for entry in inventory["models"] if entry["key"] == key]
    instance, = current["loaded_instances"]
    run("unload", instance["id"])
    print("PASS Studio idle model loaded on request", flush=True)


def check_cloud_refusal(platform, authenticated, api):
    """Require a live Studio response and an explicit negative product classification."""
    import json
    import os
    import subprocess
    import sys
    from hcm import cloud_boundary

    if platform != ("windows" if os.name == "nt" else "linux") or type(authenticated) is not bool:
        raise AssertionError("Wrong Studio platform or missing authentication mode.")
    target = ("127.0.0.1", 1234)
    expected = (401, 403) if authenticated else (200,)
    if api("/api/v1/models")[0] not in expected:
        raise AssertionError("Studio did not answer in the required authentication mode.")
    if platform == "windows":
        result = subprocess.run([sys.executable, "-I", "-c", cloud_boundary.PRODUCT_TEST],
                                input=json.dumps([target]), text=True, timeout=5, check=True, capture_output=True)
        row, = json.loads(result.stdout)
        if row[:2] != list(target):
            raise AssertionError("Unexpected recognition endpoint.")
        verdict = row[2]
    else:
        # The installed policy invokes a DynamicUser unit through the system manager.
        code = ("import sys; sys.path.insert(0, '/usr/local/lib/hermes-config-manager'); "
                "from hcm.cloud_boundary import recognise; "
                "target = ('127.0.0.1', 1234); print(recognise({target})[target])")
        verdict = subprocess.run(["sudo", "-n", "/usr/bin/python3", "-I", "-c", code],
                                 capture_output=True, text=True, check=True, timeout=8).stdout.strip()
    if verdict != "other" or verdict in cloud_boundary.PRODUCTS or api("/api/v1/models")[0] not in expected:
        raise AssertionError("Responsive Studio refusal was not proved.")
    print("PASS Studio Cloud refusal", platform, "authenticated" if authenticated else "anonymous", flush=True)
