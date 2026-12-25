# -*- coding: utf-8 -*-
"""Optional Colab / ngrok launcher for HireX.

Set GROQ_API_KEY and NGROK_AUTH_TOKEN in your environment before running.
"""

import os
import subprocess
import sys

from pyngrok import ngrok


def main() -> None:
    groq_api_key = os.getenv("GROQ_API_KEY") or os.getenv("APII")
    if not groq_api_key:
        raise RuntimeError(
            "GROQ_API_KEY environment variable is not set. "
            "Export it or add it to .env before launching."
        )

    ngrok_token = os.getenv("NGROK_AUTH_TOKEN")
    if ngrok_token:
        ngrok.set_auth_token(ngrok_token)

    subprocess.Popen(
        [sys.executable, "-m", "streamlit", "run", "app.py", "--server.port", "8501"]
    )
    public_url = ngrok.connect(addr=8501)
    print("HireX is live at:", public_url)


if __name__ == "__main__":
    main()
