"""Verify GROQ_API_KEY and GEMINI_API_KEY in .env."""

from __future__ import annotations

import os
from dotenv import load_dotenv


def main() -> None:
    load_dotenv(override=True)
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()

    if groq_key and "your_groq" not in groq_key:
        try:
            from groq import Groq

            Groq(api_key=groq_key).models.list()
            print("  [OK] GROQ_API_KEY is valid.")
        except Exception as exc:
            print(f"  [ERROR] GROQ_API_KEY check failed: {exc}")
    else:
        print("  [WARN] GROQ_API_KEY is not set.")

    if gemini_key and "your_gemini" not in gemini_key:
        try:
            from google import genai

            client = genai.Client(api_key=gemini_key)
            client.models.embed_content(model="models/gemini-embedding-001", contents=["ping"])
            print("  [OK] GEMINI_API_KEY (Embeddings) is valid.")
        except Exception as exc:
            print(f"  [ERROR] GEMINI_API_KEY check failed: {exc}")
    else:
        print("  [WARN] GEMINI_API_KEY is not set.")


if __name__ == "__main__":
    main()
