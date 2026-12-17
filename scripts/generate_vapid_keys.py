"""Print a fresh VAPID key pair for browser push notifications.

Run once:  python scripts/generate_vapid_keys.py
Then add the three lines it prints as environment variables on Vercel
(Project -> Settings -> Environment Variables) and redeploy. Keep the
private key secret; if it leaks, generate a new pair (everyone will have
to turn notifications on again).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.webpush import generate_vapid_keys  # noqa: E402

public, private = generate_vapid_keys()
print(f"VAPID_PUBLIC_KEY={public}")
print(f"VAPID_PRIVATE_KEY={private}")
print("VAPID_SUBJECT=mailto:you@example.com   # your contact email")
