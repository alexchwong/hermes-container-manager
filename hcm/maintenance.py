"""Reviewed user-scope provider startup."""
import subprocess

from hcm.privilege import write_record


def preview(home, state, request):
    action = request.get("action")
    if not isinstance(action, str):
        raise ValueError("Choose a maintenance operation.")
    if action == "provider-startup":
        from hcm.provider_startup import inspect_user

        plan = inspect_user(home, state, request.get("server"), request.get("enable"))[0]
        if "reference" in request and request["reference"] != plan["reference"]:
            raise ValueError("Startup changed. Check startup settings again.")
        return plan
    raise ValueError("This maintenance action has retired. Use Managed Hermes or Storage & Backups.")


def run(home, state, plan, record):
    result = {"status": "failed",
              "message": "Startup could not be changed. Open Configure model servers and check startup settings."}
    try:
        if preview(home, state, plan) != plan:
            raise ValueError("Startup changed. Check startup settings again.")
        from hcm.provider_startup import change_user

        change_user(home, state, plan)
        result.update(status="verified", message="Provider startup enabled." if plan["enable"] else "Provider startup disabled.")
    except ValueError as error:
        result["message"] = str(error)
    except (OSError, TypeError, KeyError, subprocess.SubprocessError):
        pass
    finally:
        write_record(record, result)
