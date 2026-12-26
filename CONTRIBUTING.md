# Contributing

Small, testable changes are welcome. Please keep the default workflow local and avoid adding a hosted service requirement.

Before opening a pull request, run:

```bash
python -m unittest discover -s tests -v
python -m compileall -q researchpack tests
```

Do not commit real datasets, credentials, model weights, or generated `.researchpack` directories. Add a temporary-project test when a change affects runtime capture or export behavior.
