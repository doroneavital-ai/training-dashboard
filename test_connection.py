"""Check the connection by listing your 5 latest activities."""
import sys
from garmin_api import get, get_token, GarminError

try:
    get_token()
    print("Access token: OK")
    acts = get("/activitylist-service/activities/search/activities?start=0&limit=5") or []
except GarminError as e:
    print("FAILED:", e)
    sys.exit(1)

print(f"\n{'Date':<17} {'Type':<22} {'Distance':>10}")
print("-" * 51)
for a in acts:
    d = (a.get("startTimeLocal") or "")[:16]
    t = ((a.get("activityType") or {}).get("typeKey") or "?").replace("_", " ")
    dist = a.get("distance") or 0
    print(f"{d:<17} {t:<22} {dist/1000:>7.2f} km")
if not acts:
    print("(no activities returned)")
