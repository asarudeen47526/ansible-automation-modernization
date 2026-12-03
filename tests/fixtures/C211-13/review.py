# aapconv-test: kind=plugin path=callback_plugins/mycallback.py
from ansible.plugins.callback import CallbackBase


class CallbackModule(CallbackBase):
    def v2_playbook_on_task_start(self, task, is_conditional):
        pass
