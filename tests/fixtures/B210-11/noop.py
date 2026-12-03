# aapconv-test: kind=plugin path=action_plugins/myaction.py
from ansible.plugins.action import ActionBase


class ActionModule(ActionBase):
    pass
