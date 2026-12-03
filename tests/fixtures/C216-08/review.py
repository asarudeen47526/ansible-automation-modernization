# aapconv-test: kind=plugin path=action_plugins/myaction.py
class ActionModule:
    def run(self):
        return self._templar._available_variables
