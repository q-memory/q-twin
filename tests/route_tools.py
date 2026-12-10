"""Walk the calls an app serves, through its OpenAPI description."""
import re

METHODS = ("get", "post", "patch", "put", "delete")


def operations(app, prefix: str = "/v1") -> list[tuple[str, str]]:
    """Every call the app serves under the prefix, as (METHOD, path template)."""
    paths = app.openapi()["paths"]
    return sorted((method.upper(), path) for path, item in paths.items() if path.startswith(prefix)
                  for method in item if method in METHODS)


def fill(path: str, **values: str) -> str:
    """The path with each {parameter} replaced: by its value when one is given, by `x` otherwise."""
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), "x"), path)
