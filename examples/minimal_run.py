from pathlib import Path

from researchpack import record_dataset, record_metric, record_param


record_dataset("data/train.csv", role="training", split="train")
record_param("seed", 42)
record_metric("validation_score", 0.91, step=1, split="validation")
Path("result.txt").write_text("example result\n", encoding="utf-8")
print("example complete")
