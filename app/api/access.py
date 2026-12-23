from starlette.responses import JSONResponse


def error_envelope(code: str, message: str, request_id=None):
    return {'id': request_id, 'status': 'failed', 'analysis': None, 'layout': None, 'warnings': [],
            'error': {'code': code, 'message': message}, 'metadata': {}}


class DigitalTwinAccess:
    def __init__(self, app, policy):
        self.app, self.policy = app, policy

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http' and (scope['path'].startswith('/api/v1/digital-twin') or scope['path'] == '/api/v1/images/preprocess') and not self.policy.allow(scope):
            return await JSONResponse(status_code=403, content=error_envelope('access_denied', 'Local access is required.'))(scope, receive, send)
        return await self.app(scope, receive, send)
