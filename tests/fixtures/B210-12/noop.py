# aapconv-test: kind=plugin path=action_plugins/myaction.py
from ansible.plugins.action import ActionBase


class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        return self._execute_module(module_name="ansible.builtin.copy", task_vars=task_vars)
