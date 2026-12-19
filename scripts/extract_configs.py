#!/usr/bin/env python3
"""Write the data of every ConfigMap in `helm template` output (stdin) into <outdir>/<name>/<key>.

Used by the config checks and the docker end-to-end run so that the vendors' own validators and
the real images read exactly the files the chart renders. Run as: python3 -I extract_configs.py OUTDIR
"""
import os
import sys

import yaml

out = sys.argv[1]
for doc in yaml.safe_load_all(sys.stdin):
    if not doc or doc.get("kind") != "ConfigMap":
        continue
    d = os.path.join(out, doc["metadata"]["name"])
    os.makedirs(d, exist_ok=True)
    for key, value in (doc.get("data") or {}).items():
        with open(os.path.join(d, key), "w", encoding="utf-8") as fh:
            fh.write(value)
