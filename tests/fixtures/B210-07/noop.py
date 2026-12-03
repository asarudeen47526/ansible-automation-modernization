# aapconv-test: kind=plugin path=library/mymod.py
from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(argument_spec={"path": {"type": "path"}, "backup": {"type": "bool"}},
                           add_file_common_args=True)
    module.exit_json(changed=False, backup=module.params.get("backup"))
