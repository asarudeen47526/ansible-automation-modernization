# aapconv-test: kind=plugin path=action_plugins/myaction.py
from ansible.plugins.action import ActionBase
from ansible.module_utils.common.file import FILE_COMMON_ARGUMENTS


class ActionModule(ActionBase):
    KEYS = FILE_COMMON_ARGUMENTS
