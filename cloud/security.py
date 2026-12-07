import hashlib
import hmac
import secrets


class RateLimiter:
    """Shared, expiring login counters across API workers. Fail closed if broker is down."""
    def __init__(self, url):
        from redis import Redis
        self.redis = Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)

    def allow(self, address):
        name = 'auth-limit:' + hashlib.sha256(address.encode()).hexdigest()
        count = self.redis.eval("local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],60) end; return n",1,name)
        return count <= 20


def hash_secret(value):
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(value.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
    return salt + ':' + digest


def verify_secret(value, stored):
    try:
        salt, expected = stored.split(':')
        actual = hashlib.scrypt(value.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False
