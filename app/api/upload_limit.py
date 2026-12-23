"""Limit the full multipart body, including boundaries, before form parsing."""
from starlette.responses import JSONResponse


class UploadBodyLimit:
    def __init__(self, app, max_bytes: int):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['path'] not in ('/api/v1/images/preprocess', '/api/v1/digital-twin/analyze', '/api/v1/digital-twin/generate', '/api/v1/digital-twin/validate') or scope['method'] != 'POST':
            return await self.app(scope, receive, send)
        chunks = []
        total = 0
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            chunk = message.get('body', b'')
            total += len(chunk)
            if total > self.max_bytes:
                if scope['path'].startswith('/api/v1/digital-twin'):
                    from app.api.access import error_envelope
                    content = error_envelope('request_size', 'Request exceeds the total size limit.')
                else:
                    content = {'code': 'request_size', 'message': 'Multipart request exceeds the total size limit.'}
                response = JSONResponse(status_code=413, content=content)
                return await response(scope, receive, send)
            chunks.append(chunk)
            if not message.get('more_body', False):
                break
        body = b''.join(chunks)
        delivered = False
        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            return await receive()
        return await self.app(scope, replay, send)
