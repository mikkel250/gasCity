"""Validate the journal before exposing its sequence numbers and event types."""

import json
import re
import sys

# jq 1.6 uses doubles for range arithmetic.
MAX_SEQUENCE = 2**53 - 1


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON member")
        obj[key] = value
    return obj


def reject_constant(_):
    raise ValueError("non-JSON numeric constant")


def collect(source, start):
    previous = -1
    projected = []
    for line_number, line in enumerate(source, 1):
        try:
            record = json.loads(line.decode("utf-8"), object_pairs_hook=unique_object,
                                parse_constant=reject_constant)
            if not isinstance(record, dict):
                raise ValueError("not an object")
            seq, kind = record.get("seq"), record.get("type")
            if not (type(seq) is int and previous < seq <= MAX_SEQUENCE and isinstance(kind, str)):
                raise ValueError("invalid or out-of-order event")
        except (ValueError, RecursionError):
            raise ValueError(f"invalid or out-of-order suspended event on line {line_number}") from None
        previous = seq
        if seq >= start:
            projected.append({"seq": seq, "type": kind})
    return projected


def main():
    if len(sys.argv) != 3 or not re.fullmatch(r"[0-9]{1,16}", sys.argv[1]):
        print("expected a starting sequence and journal path", file=sys.stderr)
        return 2
    start, path = int(sys.argv[1]), sys.argv[2]
    if start > MAX_SEQUENCE:
        print("starting sequence exceeds exact jq range", file=sys.stderr)
        return 2
    try:
        if path == "-":
            records = collect(sys.stdin.buffer, start)
        else:
            with open(path, "rb") as journal:
                records = collect(journal, start)
        for record in records:
            print(json.dumps(record, separators=(",", ":")))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    except OSError:
        print("could not read or project suspended event journal", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
