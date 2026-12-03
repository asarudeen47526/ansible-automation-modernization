# aapconv-test: kind=plugin path=action_plugins/myaction.py
class ActionModule:
    def run(self):
        return self._execute_remote_stat("/x", all_vars={}, follow=False)
