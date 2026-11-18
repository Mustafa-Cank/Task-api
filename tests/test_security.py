import importlib.util

from app import security


def load_fresh_security_module():
    # conftest swaps in a fast hasher, so load a new copy of the module
    # to see what production really uses
    spec = importlib.util.spec_from_file_location("fresh_security", security.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_production_hasher_uses_bcrypt_cost_12():
    fresh = load_fresh_security_module()
    (hasher,) = fresh.password_hash.hashers
    assert type(hasher).__name__ == "BcryptHasher"
    assert hasher.rounds == 12
    assert fresh.hash_password("secret-pass-1").startswith("$2b$12$")


def test_tests_use_the_fast_hasher():
    assert security.hash_password("secret-pass-1").startswith("$2b$04$")
    assert security.dummy_hash().startswith("$2b$04$")
