"""Persistent manual ownership and send arbitration, independent of commercial state."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import inspect
import json
import threading
from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, ForeignKey, text, func
from sqlalchemy.orm import Session


class AutoReplySuppressed(RuntimeError):
    pass


class ManualControl:
    def __init__(self, Base, engine, Contact, Message, FollowUp):
        self.engine, self.Contact, self.Message, self.FollowUp = engine, Contact, Message, FollowUp
        self.turn = ContextVar('autoresponse_turn', default=None)
        self.local_lock = threading.RLock()
        self.generation_locks = {}
        self.generation_locks_guard = threading.Lock()

        class State(Base):
            __tablename__ = 'contact_autoreply_state'
            contact_id = Column(Integer, ForeignKey('contacts.id'), primary_key=True)
            paused = Column(Boolean, nullable=False, default=False)
            revision = Column(Integer, nullable=False, default=0)
            reconciled_through = Column(Integer, nullable=False, default=0)
            paused_after = Column(Integer, nullable=False, default=0)
            changed_by = Column(String(100), nullable=False)
            changed_at = Column(DateTime(timezone=True), nullable=False)
            summary = Column(Text, nullable=False, default='')
            memory_json = Column(Text, nullable=False, default='{}')
            error = Column(String(200), nullable=False, default='')

        class Audit(Base):
            __tablename__ = 'autoreply_events'
            id = Column(Integer, primary_key=True)
            contact_id = Column(Integer, ForeignKey('contacts.id'), nullable=False, index=True)
            action = Column(String(40), nullable=False)
            actor = Column(String(100), nullable=False)
            revision = Column(Integer, nullable=False)
            created_at = Column(DateTime(timezone=True), nullable=False)

        class Origin(Base):
            __tablename__ = 'message_origins'
            message_id = Column(Integer, ForeignKey('messages.id'), primary_key=True)
            origin = Column(String(30), nullable=False)
            actor = Column(String(100), nullable=True)

        self.State, self.Audit, self.Origin = State, Audit, Origin

    @contextmanager
    def locked(self, contact_id):
        # PostgreSQL lock is shared across processes. SQLite uses the process lock
        # only for isolated tests. Never hold the application's transaction here.
        with self.local_lock if self.engine.dialect.name == 'sqlite' else _null_context():
            with Session(self.engine) as db:
                if self.engine.dialect.name == 'postgresql':
                    db.execute(text('SELECT pg_advisory_xact_lock(73142, :id)'), {'id': contact_id})
                try:
                    yield db
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise

    @contextmanager
    def generation_barrier(self, contact_id, exclusive=False):
        if self.engine.dialect.name == 'postgresql':
            with self.engine.begin() as conn:
                name = 'pg_advisory_xact_lock' if exclusive else 'pg_advisory_xact_lock_shared'
                conn.execute(text(f'SELECT {name}(73143, :id)'), {'id': contact_id})
                yield
        else:
            with self.generation_locks_guard:
                lock = self.generation_locks.setdefault(contact_id, threading.RLock())
            with lock:
                yield

    def snapshot(self, contact_id):
        with Session(self.engine) as db:
            s = db.get(self.State, contact_id)
            return self.values(s)

    @staticmethod
    def values(s):
        return dict(paused=bool(s and s.paused), revision=s.revision if s else 0,
                    reconciled_through=s.reconciled_through if s else 0,
                    summary=s.summary if s else '', error=s.error if s else '')

    def cutoff(self, db, contact_id):
        return db.query(func.max(self.Message.id)).filter(self.Message.contact_id == contact_id).scalar() or 0

    def event(self, db, s, action, actor):
        s.changed_at = datetime.now(timezone.utc)
        s.changed_by = actor
        db.add(self.Audit(contact_id=s.contact_id, action=action, actor=actor,
                          revision=s.revision, created_at=s.changed_at))

    def cancel_followups(self, db, contact_id):
        row = db.query(self.FollowUp).filter_by(contact_id=contact_id).first()
        if row:
            row.next_followup_at = None
            row.next_nurturing_at = None
            # Preserve cohort enrollment; suspension is independent.

    def pause(self, contact_id, actor):
        with self.locked(contact_id) as db:
            s = db.get(self.State, contact_id)
            if s is None:
                s = self.State(contact_id=contact_id, paused=False, revision=0,
                               reconciled_through=0, summary='', memory_json='{}', error='',
                               changed_by=actor, changed_at=datetime.now(timezone.utc))
                db.add(s)
            # Even an already paused request invalidates reconciliation in flight.
            s.paused = True
            s.revision += 1
            s.paused_after = self.cutoff(db, contact_id)
            s.error = ''
            self.event(db, s, 'PAUSE', actor)
            db.flush()
            result = self.values(s)
        # Do not hold send arbitration while waiting on another transaction's CRM row.
        with Session(self.engine) as db:
            self.cancel_followups(db, contact_id)
            db.commit()
        return result

    def automatic_allowed(self, contact_id, message_id=None):
        s = self.snapshot(contact_id)
        return not s['paused'] and not (message_id and message_id <= s['reconciled_through'])

    @contextmanager
    def generation(self, contact_id):
        old = self.turn.get()
        if old and old[0] == contact_id:
            yield  # Nested processing must retain the original generation revision.
            return
        # Serialize operations for one contact across workers. Inbound cancellation
        # and an admin approval must not both commit against the same old state.
        with self.generation_barrier(contact_id, exclusive=True):
            token = self.turn.set((contact_id, self.snapshot(contact_id)['revision']))
            try:
                yield
            finally:
                self.turn.reset(token)

    def guard_send(self, contact_id, send, manual=False):
        with self.locked(contact_id) as db:
            s = db.get(self.State, contact_id)
            if not manual:
                token = self.turn.get()
                if s and (s.paused or token != (contact_id, s.revision)):
                    raise AutoReplySuppressed('Autorespuesta pausada o respuesta anterior a un cambio manual')
            # Serializes provider acceptance with pause acknowledgement.
            return send()

    def wrap_generation(self, function, contact_arg=None, number_arg=None, resolver=None):
        sig = inspect.signature(function)
        def identify(args, kwargs):
            bound = sig.bind(*args, **kwargs).arguments
            if contact_arg:
                contact = bound.get(contact_arg)
                return getattr(contact, 'contact_id', None) or getattr(contact, 'id', None)
            if resolver:
                return resolver(bound)
            number = str(bound.get(number_arg, '')).replace('whatsapp:', '')
            with Session(self.engine) as db:
                row = db.query(self.Contact).filter_by(phone_number=number).first()
                return row.id if row else None
        if inspect.iscoroutinefunction(function):
            @wraps(function)
            async def async_wrapped(*args, **kwargs):
                cid = identify(args, kwargs)
                if cid is None:
                    return await function(*args, **kwargs)
                with self.generation(cid):
                    return await function(*args, **kwargs)
            return async_wrapped
        @wraps(function)
        def wrapped(*args, **kwargs):
            cid = identify(args, kwargs)
            if cid is None:
                return function(*args, **kwargs)
            with self.generation(cid):
                return function(*args, **kwargs)
        return wrapped

    def resume(self, contact_id, actor, extract, apply):
        # Drain pre-pause AI work before applying the reconciled context. Pause
        # itself never waits for model generation, only for an accepted send.
        expected_revision = self.snapshot(contact_id)['revision']
        with self.generation_barrier(contact_id, exclusive=True):
            pass
        # Release the drain barrier before extraction: inbound messages must keep
        # being recorded. A changed cutoff below invalidates the analysis.
        return self._resume(contact_id, actor, extract, apply, expected_revision)

    def _resume(self, contact_id, actor, extract, apply, expected_revision):
        with self.locked(contact_id) as db:
            s = db.get(self.State, contact_id)
            if not s or not s.paused:
                return self.values(s)
            if s.revision != expected_revision:
                raise ValueError('La pausa cambió mientras se esperaba el turno anterior.')
            revision, cutoff = s.revision, self.cutoff(db, contact_id)
            messages = db.query(self.Message).filter_by(contact_id=contact_id).order_by(self.Message.id).all()
            origins = dict(db.query(self.Origin.message_id, self.Origin.origin).join(
                self.Message, self.Message.id == self.Origin.message_id).filter(self.Message.contact_id == contact_id).all())
            transcript = '\n'.join(f'[{m.id}] {"USUARIO" if m.direction == "incoming" else origins.get(m.id, "COLEGIO_ORIGEN_DESCONOCIDO")}: {m.content}' for m in messages)
        # Network/model operation outside the lock, with autoresponse still paused.
        try:
            result = extract(transcript) if transcript else {'exitoso': True, 'memoria': {}}
            if not result.get('exitoso') or not isinstance(result.get('memoria'), dict):
                raise ValueError('No fue posible reconstruir el contexto; la autorespuesta sigue apagada.')
            with self.locked(contact_id) as db:
                s = db.get(self.State, contact_id)
                if not s.paused or s.revision != revision or self.cutoff(db, contact_id) != cutoff:
                    raise ValueError('La conversación cambió durante el análisis. Vuelve a activar para actualizarlo.')
                contact = db.get(self.Contact, contact_id)
                apply(db, contact, result['memoria'])
                s.memory_json = json.dumps(result, ensure_ascii=False)
                s.summary = str(result['memoria'].get('resumen_relacion', ''))
                s.reconciled_through = cutoff
                s.revision += 1
                s.paused = False
                s.error = ''
                self.cancel_followups(db, contact_id)
                self.event(db, s, 'RESUME_RECONCILED', actor)
                return self.values(s)
        except Exception:
            with self.locked(contact_id) as db:
                s = db.get(self.State, contact_id)
                if s and s.paused and s.revision == revision:
                    s.error = 'No se completó el análisis. La autorespuesta sigue apagada; vuelve a intentarlo.'
                    self.event(db, s, 'RECONCILIATION_FAILED', actor)
            raise


@contextmanager
def _null_context():
    yield
