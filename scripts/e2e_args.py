#!/usr/bin/env python3
"""Print the pinned image, container args and env of the first Deployment in `helm template`
output (stdin), one per line: IMAGE=..., ARG=..., ENV=NAME=value. Used by e2e-docker.sh."""
import sys

import yaml

for doc in yaml.safe_load_all(sys.stdin):
    if doc and doc.get("kind") == "Deployment":
        c = doc["spec"]["template"]["spec"]["containers"][0]
        print("IMAGE=" + c["image"])
        for a in c.get("args", []):
            print("ARG=" + a)
        for e in c.get("env", []):
            if "value" in e and not e["name"].startswith("OTEL_"):
                print(f"ENV={e['name']}={e['value']}")
        break
