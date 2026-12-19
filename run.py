"""JARVIS launcher.   python run.py            -> window
                     python run.py --cli      -> text mode
                     python run.py --check    -> diagnostics (libraries, API keys, microphone, free APIs)
                     python run.py --bench    -> measured latency (local routing + each provider)"""
import sys

if __name__ == "__main__":
    from jarvis import main as m
    if "--check" in sys.argv:
        sys.exit(m.run_check())
    if "--bench" in sys.argv:
        sys.exit(m.run_bench())
    if "--cli" in sys.argv:
        sys.exit(m.run_cli())
    sys.exit(m.run_gui())
