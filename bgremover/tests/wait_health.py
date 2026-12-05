import sys
import time
import urllib.request

url = sys.argv[1]
seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 40.0
deadline = time.time() + seconds
while time.time() < deadline:
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            if response.status == 200:
                print("HEALTH_OK")
                sys.exit(0)
    except Exception:
        pass
    time.sleep(1)
print("HEALTH_TIMEOUT")
sys.exit(1)
