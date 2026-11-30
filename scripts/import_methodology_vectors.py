"""python -m scripts.import_methodology_vectors --init-db"""

import argparse
import json

from app.services.methodology_vectors import import_vectors


def main():
    """Embed changed public passages and atomically activate a complete corpus."""

    # 1. Parse the explicit schema-initialization option.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--init-db', action='store_true')
    args = parser.parse_args()

    # 2. Import or reuse vectors and print the resulting status.
    try:
        result = import_vectors(init_db=args.init_db)
        print(json.dumps(result))

    # 3. Report only the failure class and return a nonzero exit code.
    except Exception as error:
        print('Methodology vector import failed:', type(error).__name__)
        return 1

    # 4. Signal a successful import to the caller.
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
