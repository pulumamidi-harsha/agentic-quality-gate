import hashlib
import subprocess

api_key = "python_live_api_key_1234567890"

def run(user_cmd: str) -> None:
    subprocess.run(user_cmd, shell=True)
    eval("1+1")
    hashlib.md5(b"x")
