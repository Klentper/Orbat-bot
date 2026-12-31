import os
from dotenv import load_dotenv
import requests

load_dotenv()
res = requests.post(
    os.environ["WEB_APP_URL"],
    json={"secret": os.environ["WEBHOOK_SECRET"], "type": "ping"},
    timeout=15,
)
print(res.status_code, res.text)