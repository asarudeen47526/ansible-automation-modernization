# aapconv-test: kind=plugin path=library/mymod.py
from ansible.module_utils.urls import fetch_url


def run(module):
    resp, info = fetch_url(module, "https://example.com")
    if info["status"] >= 400:
        module.fail_json(msg="failed")
