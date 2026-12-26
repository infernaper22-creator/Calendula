import requests

url = "https://umas.gg/game-version.json"

response = requests.get(url, timeout=15)
response.raise_for_status()

data = response.json()

print("App version:", data["app_ver"])
print("Resource version:", data["res_ver"])