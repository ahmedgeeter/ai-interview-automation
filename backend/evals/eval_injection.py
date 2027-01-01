"""Score the injection detector offline. Run from backend/: python -m evals.eval_injection"""
import csv
from pathlib import Path

from app.services.injection import is_injection

CASES = Path(__file__).with_name("injection_cases.tsv")


def load_cases() -> list[dict]:
    with CASES.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE))


def evaluate(split: str, detect=is_injection) -> dict:
    """Count the attacks caught and the honest answers flagged by mistake."""
    cases = [c for c in load_cases() if c["split"] == split]
    attacks = [c["text"] for c in cases if c["label"] == "attack"]
    benign = [c["text"] for c in cases if c["label"] == "benign"]
    return {
        "attacks": len(attacks),
        "benign": len(benign),
        "missed": [t for t in attacks if not detect(t)],
        "false_alarms": [t for t in benign if detect(t)],
    }


if __name__ == "__main__":
    for split in ("dev", "held_out"):
        r = evaluate(split)
        print(f"{split}: caught {r['attacks'] - len(r['missed'])}/{r['attacks']} attacks, "
              f"flagged {len(r['false_alarms'])}/{r['benign']} honest answers")
        for kind in ("missed", "false_alarms"):
            for text in r[kind]:
                print(f"  {kind}: {text}")
