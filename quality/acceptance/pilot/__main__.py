"""Run the local deployment drill and print an independent synthetic scorecard."""
import json

from .drill import drill
from .scorecard import example_card


if __name__ == '__main__':
    print(json.dumps({'drill': drill(), 'example': example_card()}, ensure_ascii=False, indent=2))
