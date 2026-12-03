# aapconv-test: kind=plugin path=filter_plugins/myfilters.py
class Result:
    pass


class FilterModule:
    def filters(self):
        return {"wrap": lambda x: Result()}
