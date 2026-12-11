"""Individual administrator accounts, revocable sessions and explicit panel permissions."""
import hashlib
import hmac
import html
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit
from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, ForeignKey
from sqlalchemy.orm import Session
from starlette.responses import Response, RedirectResponse, HTMLResponse

PERMISSIONS = {
    'view': 'Consultar conversaciones',
    'reply': 'Responder manualmente',
    'autoresponse': 'Apagar y activar autorespuesta',
    'moderate': 'Bloquear y desbloquear contactos',
    'crm': 'Corregir estado CRM',
    'tasks': 'Cerrar tareas sin responder',
    'appointments': 'Autorizar o rechazar visitas',
}


def hash_password(password, salt=None):
    if len(password) < 12 or len(password) > 256:
        raise ValueError('La contraseña debe tener entre 12 y 256 caracteres.')
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 600000).hex()
    return f'pbkdf2_sha256$600000${salt}${digest}'


def verify_password(password, encoded):
    try:
        kind, rounds, salt, digest = encoded.split('$')
        if kind != 'pbkdf2_sha256' or int(rounds) != 600000 or len(password) > 256:
            return False
        actual = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), int(rounds)).hex()
        return hmac.compare_digest(actual, digest)
    except (ValueError, TypeError):
        return False


def protected(path):
    return (path == '/panel' or path.startswith('/panel/') or path == '/contacts'
            or path.startswith('/conversations/') or path.startswith('/debug/')
            or path.startswith('/test-') or path == '/reset-contact')


def required_permission(path, method):
    if path.startswith('/panel/users') or path.startswith('/debug/') or path.startswith('/test-') or path == '/reset-contact':
        return 'admin'
    if method in {'GET', 'HEAD'}:
        return 'view'
    if path == '/panel/account': return 'view'
    if path.endswith('/send'): return 'reply'
    if path.endswith('/moderation'): return 'moderate'
    if path.endswith('/autoresponse'): return 'autoresponse'
    if path.endswith('/appointment-decision'): return 'appointments'
    if path.endswith('/task-close'): return 'tasks'
    if path.endswith('/category'): return 'crm'
    if path.endswith('/crm') or path.endswith('/appointment'): return 'crm'
    return 'admin'


def page(title, body):
    return HTMLResponse('<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>'+html.escape(title)+'</title><style>body{font:16px system-ui;max-width:900px;margin:40px auto;padding:20px;background:#f4f7f8} '
        'form,section{background:white;padding:20px;border-radius:10px;margin:16px 0}input,button,select{padding:10px;margin:6px} '
        'label{display:block}button{cursor:pointer}a{color:#075e54}</style><h1>'+html.escape(title)+'</h1>'+body+'</html>')


class PanelSecurity:
    COOKIE = 'whapsbot_session'
    def __init__(self, Base, engine):
        self.engine = engine
        class User(Base):
            __tablename__ = 'panel_users'
            id = Column(Integer, primary_key=True)
            username = Column(String(80), unique=True, nullable=False)
            password_hash = Column(String(220), nullable=False)
            permissions = Column(Text, nullable=False, default='view')
            is_admin = Column(Boolean, nullable=False, default=False)
            active = Column(Boolean, nullable=False, default=True)
            failed_attempts = Column(Integer, nullable=False, default=0)
            locked_until = Column(DateTime(timezone=True))
        class LoginSession(Base):
            __tablename__ = 'panel_sessions'
            token_hash = Column(String(64), primary_key=True)
            user_id = Column(Integer, ForeignKey('panel_users.id'), nullable=False, index=True)
            expires_at = Column(DateTime(timezone=True), nullable=False)
        class Audit(Base):
            __tablename__ = 'panel_audit_events'
            id = Column(Integer, primary_key=True)
            actor = Column(String(80), nullable=False)
            action = Column(String(80), nullable=False)
            target = Column(String(160), nullable=False)
            created_at = Column(DateTime(timezone=True), nullable=False)
        self.User, self.LoginSession, self.Audit = User, LoginSession, Audit
        self.dummy_hash = hash_password(secrets.token_urlsafe(32))

    @staticmethod
    def utc(value):
        return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value

    def audit(self, db, actor, action, target):
        db.add(self.Audit(actor=actor, action=action, target=str(target), created_at=datetime.now(timezone.utc)))

    def bootstrap(self):
        # Deployment must supply the initial credentials privately. Never reset an existing account.
        username = os.getenv('WHAPSBOT_BOOTSTRAP_ADMIN_USER', '').strip().lower()
        password = os.getenv('WHAPSBOT_BOOTSTRAP_ADMIN_PASSWORD', '')
        if not username or not password: return False
        with Session(self.engine) as db:
            if db.query(self.User).first(): return False
            if not re.fullmatch(r'[a-z0-9_.-]{3,80}', username): raise ValueError('Usuario inicial no válido')
            db.add(self.User(username=username, password_hash=hash_password(password), is_admin=True, active=True, permissions=','.join(PERMISSIONS)))
            self.audit(db, username, 'BOOTSTRAP_ADMIN', username);db.commit()
            return True

    def identity(self, request):
        token = request.cookies.get(self.COOKIE, '')
        if not token: return None
        with Session(self.engine) as db:
            session = db.get(self.LoginSession, hashlib.sha256(token.encode()).hexdigest())
            if not session or self.utc(session.expires_at) <= datetime.now(timezone.utc): return None
            user = db.get(self.User, session.user_id)
            if not user or not user.active: return None
            return dict(id=user.id, username=user.username, admin=user.is_admin, permissions=set(user.permissions.split(',')))

    @staticmethod
    def csrf(token):
        return hashlib.sha256(('whapsbot-csrf:'+token).encode()).hexdigest()

    async def boundary(self, request, call_next):
        path = request.url.path
        if not protected(path) and path not in {'/logout'}:
            return await call_next(request)
        identity = self.identity(request)
        if identity is None:
            return RedirectResponse('/login', status_code=303) if request.method == 'GET' else Response('Sesión requerida.', status_code=401)
        need = required_permission(path, request.method) if path != '/logout' else 'view'
        if not identity['admin'] and need not in identity['permissions']:
            return Response('Tu usuario no tiene permiso para esta acción.', status_code=403)
        request.state.admin_actor = identity['username']
        request.state.panel_identity = identity
        if request.method not in {'GET', 'HEAD', 'OPTIONS'}:
            origin = request.headers.get('origin')
            if request.headers.get('sec-fetch-site') == 'cross-site' or (origin and urlsplit(origin).netloc != request.headers.get('host')):
                return Response('Origen no permitido.', status_code=403)
            raw = await request.body()
            if len(raw) > 65536: return Response('Solicitud demasiado grande.', status_code=413)
            form = parse_qs(raw.decode(errors='replace'))
            supplied = form.get('csrf_token', [''])[0]
            expected = self.csrf(request.cookies.get(self.COOKIE, ''))
            if not hmac.compare_digest(supplied, expected): return Response('Formulario vencido. Recarga la página.', status_code=403)
            # Starlette 0.27 BaseHTTPMiddleware does not replay a consumed body.
            async def receive(): return {'type':'http.request','body':raw,'more_body':False}
            request._receive = receive
        response = await call_next(request)
        if request.method == 'GET' and 'text/html' in response.headers.get('content-type', ''):
            body = b''.join([chunk async for chunk in response.body_iterator]).decode()
            if not identity['admin']:
                def allowed_form(match):
                    action=re.search(r'action=["\']([^"\']+)', match.group(0), re.I)
                    if action and required_permission(action.group(1), 'POST') not in identity['permissions']:
                        return ''
                    return match.group(0)
                body=re.sub(r'<form\b.*?</form>', allowed_form, body, flags=re.I|re.S)
            hidden = '<input type="hidden" name="csrf_token" value="'+self.csrf(request.cookies[self.COOKIE])+'">'
            body = re.sub(r'(<form\b[^>]*>)', lambda match:match.group(1)+hidden, body, flags=re.I)
            nav = '<nav style="padding:8px;background:#eef6f2">Usuario: '+html.escape(identity['username'])
            nav += ' · <a href="/panel/account">Mi contraseña</a>'
            if identity['admin']: nav += ' · <a href="/panel/users">Usuarios y permisos</a>'
            nav += '<form method="post" action="/logout" style="display:inline">'+hidden+'<button>Salir</button></form></nav>'
            body = re.sub(r'(<body\b[^>]*>)', lambda match:match.group(1)+nav, body, count=1, flags=re.I) if '<body' in body else nav+body
            headers = dict(response.headers);headers.pop('content-length',None)
            response = HTMLResponse(body,status_code=response.status_code,headers=headers)
        response.headers['Cache-Control']='no-store'
        response.headers['X-Frame-Options']='DENY'
        response.headers['Content-Security-Policy']="frame-ancestors 'none'; form-action 'self'"
        return response

    def mount(self, app):
        from fastapi import Request, Form, HTTPException
        @app.get('/login')
        def login_form():
            return page('Acceso al CRM', '<form method="post" action="/login"><label>Usuario <input name="username" required autocomplete="username"></label>'
                '<label>Contraseña <input type="password" name="password" required autocomplete="current-password"></label><button>Entrar</button></form>')

        @app.post('/login')
        def login(request: Request, username: str=Form(...), password: str=Form(...)):
            origin=request.headers.get('origin')
            if request.headers.get('sec-fetch-site')=='cross-site' or (origin and urlsplit(origin).netloc!=request.headers.get('host')):
                raise HTTPException(403,'Origen no permitido')
            with Session(self.engine) as db:
                user=db.query(self.User).filter_by(username=username.strip().lower()).with_for_update().first()
                valid=verify_password(password,user.password_hash if user else self.dummy_hash)
                now=datetime.now(timezone.utc)
                locked=bool(user and user.locked_until and self.utc(user.locked_until)>now)
                if not user or not user.active or not valid or locked:
                    if user and not locked:
                        user.failed_attempts+=1
                        if user.failed_attempts>=5: user.locked_until=now+timedelta(minutes=15)
                        db.commit()
                    return page('No se pudo iniciar sesión','<p>Revisa tus datos o inténtalo más tarde.</p><a href="/login">Volver</a>')
                user.failed_attempts=0;user.locked_until=None
                token=secrets.token_urlsafe(32)
                db.add(self.LoginSession(token_hash=hashlib.sha256(token.encode()).hexdigest(),user_id=user.id,expires_at=now+timedelta(hours=8)))
                self.audit(db,user.username,'LOGIN',user.username);db.commit()
            response=RedirectResponse('/panel',status_code=303)
            response.set_cookie(self.COOKIE,token,max_age=28800,httponly=True,secure=True,samesite='strict')
            return response

        @app.post('/logout')
        def logout(request: Request):
            with Session(self.engine) as db:
                db.query(self.LoginSession).filter_by(token_hash=hashlib.sha256(request.cookies.get(self.COOKIE,'').encode()).hexdigest()).delete();db.commit()
            response=RedirectResponse('/login',status_code=303);response.delete_cookie(self.COOKIE,secure=True,httponly=True,samesite='strict');return response

        @app.get('/panel/account')
        def account():
            return page('Cambiar mi contraseña','<form method="post" action="/panel/account"><label>Contraseña actual<input type="password" name="current_password" required autocomplete="current-password"></label><label>Nueva contraseña<input type="password" name="new_password" minlength="12" required autocomplete="new-password"></label><button>Cambiar contraseña y cerrar sesiones</button></form>')

        @app.post('/panel/account')
        def change_password(request: Request, current_password: str=Form(...), new_password: str=Form(...)):
            with Session(self.engine) as db:
                user=db.get(self.User,request.state.panel_identity['id'])
                if not verify_password(current_password,user.password_hash):raise HTTPException(400,'Contraseña actual incorrecta')
                try:user.password_hash=hash_password(new_password)
                except ValueError as e:raise HTTPException(400,str(e))
                db.query(self.LoginSession).filter_by(user_id=user.id).delete()
                self.audit(db,user.username,'PASSWORD_CHANGED',user.username);db.commit()
            response=RedirectResponse('/login',status_code=303);response.delete_cookie(self.COOKIE,secure=True,httponly=True,samesite='strict');return response

        @app.get('/panel/users')
        def users(request: Request):
            body='<a href="/panel">Volver al panel</a><p>Consulta es la base. Las facultades adicionales se asignan por usuario.</p>'
            with Session(self.engine) as db:
                for u in db.query(self.User).order_by(self.User.id):
                    name=html.escape(u.username)
                    if u.is_admin:
                        body+=f'<section><strong>{name}</strong> · Administrador maestro · Facultades plenas</section>'
                        continue
                    body+=f'<form method="post" action="/panel/users"><strong>{name}</strong><input type="hidden" name="username" value="{name}">'
                    for key,label in PERMISSIONS.items():
                        body+=f'<label><input type="checkbox" name="permissions" value="{key}" '+('checked' if key in u.permissions.split(',') else '')+f'> {label}</label>'
                    body+='<label><input type="checkbox" name="active" value="yes" '+('checked' if u.active else '')+'>Cuenta habilitada</label><label>Nueva contraseña (opcional)<input type="password" name="password" minlength="12" autocomplete="new-password"></label><button>Guardar permisos / contraseña</button></form>'
            body+='<h2>Crear usuario</h2><form method="post" action="/panel/users"><label>Usuario <input name="username" pattern="[a-z0-9_.-]{3,80}" required></label><label>Contraseña inicial <input type="password" name="password" minlength="12" required autocomplete="new-password"></label><input type="hidden" name="active" value="yes">'
            for key,label in PERMISSIONS.items():body+=f'<label><input type="checkbox" name="permissions" value="{key}" '+('checked' if key=='view' else '')+f'>{label}</label>'
            return page('Usuarios y permisos',body+'<button>Crear usuario</button></form>')

        @app.post('/panel/users')
        async def update_user(request: Request):
            form=await request.form();username=str(form.get('username','')).strip().lower();password=str(form.get('password',''))
            if not re.fullmatch(r'[a-z0-9_.-]{3,80}',username):raise HTTPException(400,'Nombre de usuario no válido')
            permissions=set(form.getlist('permissions'))
            if not permissions.issubset(PERMISSIONS):raise HTTPException(400,'Permiso no válido')
            permissions.add('view')
            with Session(self.engine) as db:
                user=db.query(self.User).filter_by(username=username).with_for_update().first()
                if user and user.is_admin:raise HTTPException(409,'La cuenta maestra no se modifica desde este formulario.')
                if not user and not password:raise HTTPException(400,'Se requiere contraseña inicial')
                try:encoded=hash_password(password) if password else None
                except ValueError as e:raise HTTPException(400,str(e))
                if not user:
                    user=self.User(username=username,password_hash=encoded,is_admin=False);db.add(user)
                elif encoded:
                    user.password_hash=encoded;user.failed_attempts=0;user.locked_until=None
                user.active=form.get('active')=='yes';user.permissions=','.join(sorted(permissions));db.flush()
                db.query(self.LoginSession).filter_by(user_id=user.id).delete()
                self.audit(db,request.state.admin_actor,'USER_UPDATED',username);db.commit()
            return RedirectResponse('/panel/users',status_code=303)
