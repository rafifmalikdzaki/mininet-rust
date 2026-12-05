"""Create the pinned fixture's four hosted CAs on the local Krill socket."""

import json
from pathlib import Path
import subprocess
import time


def request(path, body=None):
    cmd = ["curl", "-fsS", "--unix-socket", "krill.sock",
           "-H", "Authorization: Bearer " + Path("token").read_text().strip()]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "--data-binary", json.dumps(body)]
    result = subprocess.check_output(cmd + ["http://localhost/api/v1/" + path])
    return json.loads(result) if result.strip() else None


for idx in range(1, 5):
    handle = f"as6500{idx}"
    ca = "cas/" + handle
    request("cas", {"handle": handle})
    child = request(ca + "/id/child_request.json")
    resources = {"asn": f"AS6500{idx}", "ipv4": f"10.{idx}.0.0/24", "ipv6": ""}
    parent = request("cas/testbed/children", {"handle": handle, "id_cert": child["id_cert"], "resources": resources})
    request(ca + "/parents", {"handle": "testbed", "response": parent})
    repo = request("pubd/publishers", request(ca + "/id/publisher_request.json"))
    request(ca + "/repo", {"repository_response": repo})
for idx in range(1, 5):
    ca = f"cas/as6500{idx}"
    for _ in range(60):
        info = request(ca)
        if info.get("resources", {}).get("ipv4") == f"10.{idx}.0.0/24":
            break
        time.sleep(.5)
    else:
        raise ValueError(f"Expected resource missing in {ca}: {info.get('resources')}")
    print(ca, info["resources"])
