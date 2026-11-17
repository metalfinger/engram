"""The speaker key is derived, never minted — see session_identity's docstring."""

from engram_server.session_identity import NameMemory, derive_speaker_key


def test_header_wins_and_is_stable():
    a = derive_speaker_key(session_header="abc", subject="u", client_id="c", name="mac")
    assert a == derive_speaker_key(session_header="abc")
    assert a.startswith("s-")
    assert a != derive_speaker_key(session_header="abd")


def test_name_is_stable_across_calls_and_case():
    a = derive_speaker_key(subject="u", name="Mac ")
    assert a == derive_speaker_key(subject="u", name="mac")
    assert a.startswith("n-")


def test_name_does_not_depend_on_the_client():
    # The same named speaker reconnecting through a different app install is the
    # same voice — the name is the identity.
    assert derive_speaker_key(subject="u", client_id="c1", name="mac") == derive_speaker_key(
        subject="u", client_id="c2", name="mac"
    )


def test_same_name_different_users_differ():
    assert derive_speaker_key(subject="u1", name="mac") != derive_speaker_key(
        subject="u2", name="mac"
    )


def test_two_names_differ():
    assert derive_speaker_key(subject="u", name="mac") != derive_speaker_key(
        subject="u", name="win"
    )


def test_client_fallback_is_stable_not_random():
    k = derive_speaker_key(subject="u", client_id="cid")
    assert k == derive_speaker_key(subject="u", client_id="cid")
    assert k.startswith("c-")
    assert k != derive_speaker_key(subject="u", client_id="other")


def test_nothing_known_is_empty():
    assert derive_speaker_key() == ""
    assert derive_speaker_key(subject="u") == ""


def test_name_memory_recalls_then_expires():
    m = NameMemory()
    t = [0.0]
    m.remember("u", "c", "mac", now=lambda: t[0])
    t[0] = 7199
    assert m.recall("u", "c", now=lambda: t[0]) == "mac"
    t[0] = 7201
    assert m.recall("u", "c", now=lambda: t[0]) == ""


def test_name_memory_is_per_client_and_ignores_blanks():
    m = NameMemory()
    m.remember("u", "c1", "mac")
    m.remember("u", "c1", "  ")
    m.remember("u", "", "ghost")
    assert m.recall("u", "c1") == "mac"
    assert m.recall("u", "c2") == ""
    assert m.recall("u", "") == ""
