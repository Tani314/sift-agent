# sift-agent

An incident-investigation agent that answers questions about structured logs
by querying them with [Sift](https://github.com/Tani314/sift).

Work in progress. See [DESIGN.md](DESIGN.md) for goals and architecture.

## Quick start (so far)

```console
$ go install github.com/Tani314/sift/cmd/sift@latest
$ uv sync
$ uv run sift-agent-gen --out data/generated     # synthetic incident scenarios
$ uv run pytest
```
