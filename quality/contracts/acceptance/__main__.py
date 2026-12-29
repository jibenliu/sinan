"""Replay A-1 locally and fail on any unreviewed change to a frozen example."""

import json

from .boundary import SPEC, read
from .examples import load_example, messages, replay


def main():
    observed = {
        name: replay(*load_example(name)) for name in ("wheel", "pagination", "paid-export")
    }
    expected = read(SPEC / "digests.json")
    if expected != observed:
        raise SystemExit("A-1 digest or coverage changed. Review contracts/acceptance/v1/digests.json")
    for name, message in messages().items():
        if read(SPEC / "messages" / (name + ".json")) != message:
            raise SystemExit(f"A-1 {name} wire example changed")
    print(json.dumps(observed, indent=2))


if __name__ == "__main__":
    main()
