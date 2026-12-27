"""Entry point for hosts that look for ``streamlit_app.py`` (e.g. Streamlit Community Cloud).

Runs the dashboard in ``app/dashboard.py``; locally you can run either file.
"""
import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).resolve().parent / "app" / "dashboard.py"), run_name="__main__")
