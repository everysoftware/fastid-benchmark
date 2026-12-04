"""CLI анализа исследования по явному manifest."""

import argparse
from pathlib import Path

from analyzer.study import analyze


def main(argv=None):
    parser = argparse.ArgumentParser(description="Анализ IAM benchmark по manifest v1")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    trials, summary, _, _ = analyze(args.manifest, args.output)
    print(
        f"Проанализировано прогонов: {len(trials)}; групп без quality flags: {len(summary)}. Отчёт: {args.output.resolve()}"
    )


if __name__ == "__main__":
    main()
