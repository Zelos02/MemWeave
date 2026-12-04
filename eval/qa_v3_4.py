"""Run the v3.4 release acceptance suites with the approved shared budget."""

from eval.qa_v3_3_1 import main as run_acceptance


def main(argv=None):
    return run_acceptance(argv, release_id="v3_4", token_limit=240_000)


if __name__ == "__main__":
    raise SystemExit(main())
