"""Local user accounts and server-side sessions. No accounting data here."""
import hashlib, hmac, secrets, re, time
from fastapi import HTTPException

SESSION_COOKIE = 'escritura_session'
SESSION_SECONDS = 12 * 60 * 60
ITERATIONS = 600_000

def username(value):
    name = str(value or '').strip().lower()
    if not re.fullmatch(r'[a-z0-9][a-z0-9_.@-]{2,79}', name):
        raise HTTPException(400, 'Usuário: use de 3 a 80 caracteres (letras sem acentos, números, ponto, _, @ ou hífen).')
    return name

def password(value):
    if not isinstance(value,str) or not 12 <= len(value) <= 200:
        raise HTTPException(400, 'A senha deve ter entre 12 e 200 caracteres.')
    return value

def encode(value):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256',value.encode(),bytes.fromhex(salt),ITERATIONS).hex()
    return f'{ITERATIONS}${salt}${digest}'

def verify(value, encoded):
    if not isinstance(value,str) or len(value)>200:return False
    rounds,salt,digest=encoded.split('$')
    actual=hashlib.pbkdf2_hmac('sha256',value.encode(),bytes.fromhex(salt),int(rounds)).hex()
    return hmac.compare_digest(actual,digest)

def token_hash(token):return hashlib.sha256(token.encode()).hexdigest()

def initialize(c, initial_user, initial_password):
    c.executescript('''CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','user')), active INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username), expires INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS sessions_user ON sessions(username);
    CREATE TABLE IF NOT EXISTS login_limits(key TEXT PRIMARY KEY, attempts INTEGER NOT NULL, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS user_audit(id INTEGER PRIMARY KEY, actor TEXT NOT NULL, target TEXT NOT NULL, event TEXT NOT NULL, at TEXT NOT NULL);''')
    c.execute('BEGIN IMMEDIATE')
    if not c.execute('SELECT 1 FROM users LIMIT 1').fetchone():
        c.execute("INSERT INTO users(username,password_hash,role,created) VALUES(?,?,'admin',datetime('now'))",(initial_user,encode(initial_password())))
    if 'owner' not in {r['name'] for r in c.execute('PRAGMA table_info(companies)')}:
        c.execute('ALTER TABLE companies ADD COLUMN owner TEXT REFERENCES users(username)')
        administrator=c.execute("SELECT username FROM users WHERE role='admin' ORDER BY created,username LIMIT 1").fetchone()[0]
        c.execute('UPDATE companies SET owner=? WHERE owner IS NULL',(administrator,))
    c.execute('CREATE INDEX IF NOT EXISTS companies_owner ON companies(owner,active)')
    # Reject new orphan companies even if a future route forgets to supply ownership.
    c.execute("CREATE TRIGGER IF NOT EXISTS company_owner_required BEFORE INSERT ON companies WHEN NEW.owner IS NULL BEGIN SELECT RAISE(ABORT,'owner required'); END")
    c.execute("CREATE TRIGGER IF NOT EXISTS company_owner_immutable BEFORE UPDATE OF owner ON companies WHEN NEW.owner IS NOT OLD.owner BEGIN SELECT RAISE(ABORT,'owner immutable'); END")

def record(c,actor,target,event):
    c.execute("INSERT INTO user_audit(actor,target,event,at) VALUES(?,?,?,datetime('now'))",(actor,target,event))
