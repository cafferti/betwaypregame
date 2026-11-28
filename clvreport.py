"""Run:  python clv_report.py   -> writes bets_explorer.html (a standalone copy of the bets report) and prints its path.
The live version is at http://127.0.0.1:8765/report (linked from the dashboard header)."""

import bets_explorer

if __name__ == "__main__":
    print("written:", bets_explorer.write_snapshot())
