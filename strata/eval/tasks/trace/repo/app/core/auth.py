import functools


class Unauthorized(Exception):
    pass


def require_auth(function):
    @functools.wraps(function)
    def guarded(request):
        if not request.get("user"):
            raise Unauthorized()
        return function(request)
    return guarded


def require_role(role):
    def decorate(function):
        @functools.wraps(function)
        def guarded(request):
            if role not in (request.get("user") or {}).get("roles", ()):
                raise Unauthorized()
            return function(request)
        return guarded
    return decorate
