"""Make a reproducible build input from the public rule sources."""
import argparse
from pathlib import Path

from engine import ROOT, jsonl, read, rows, save, write

parser = argparse.ArgumentParser()
parser.add_argument("--out", required=True)
parser.add_argument("--decision-spec", type=Path)
parser.add_argument("--model", default="")
parser.add_argument("--backend", choices=("local", "remote"), default="local")
args = parser.parse_args()
out = Path(args.out)
rulebook = ROOT / "01_规则包"
jsonl(out / "rules.jsonl", rows(rulebook / "基础规则版本.jsonl") + rows(rulebook / "进阶规则60条.jsonl"))
config = {
    "model": args.model,
    "backend": args.backend,
    "general": read(rulebook / "规则总则.md"),
    "supplement": read(rulebook / "规则口径补充说明.md"),
}
if args.decision_spec:
    config["decision_spec"] = "decision-spec.json"
    save(out / config["decision_spec"], read(args.decision_spec))
write(out / "config.json", config)
