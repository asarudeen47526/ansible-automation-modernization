# aapconv-test: kind=plugin
try:
    from urllib2 import urlopen  # guarded: falls back on Python 3
except ImportError:
    from urllib.request import urlopen

from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(argument_spec={})
    module.exit_json(changed=False, ok=bool(urlopen))
