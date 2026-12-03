"""Verify native exports from an authored pile-cap detail terminal job."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from infrastructure.autocad.pile_cap_verification import read, render_preview, source_checks


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input",type=Path,required=True)
    parser.add_argument("--job",type=Path,required=True)
    args=parser.parse_args()
    src=read(args.input)
    native=read(args.job/"native_entities.json")
    response=read(args.job/"response.json")
    result=source_checks(src,native,response)
    result["source_sha256"]=hashlib.sha256(args.input.read_bytes()).hexdigest()
    result["dwg_sha256"]=hashlib.sha256(Path(native["source"]).read_bytes()).hexdigest()
    result["engineering_approval"]="synthetic demonstration only"
    (args.job/"pile-cap-verification.json").write_text(json.dumps(result,indent=2),encoding="utf-8")
    if result["passed"]:
        render_preview(native,response,args.job/"preview.svg")
    print(json.dumps(result,indent=2))
    return 0 if result["passed"] else 2


if __name__=="__main__":
    raise SystemExit(main())
