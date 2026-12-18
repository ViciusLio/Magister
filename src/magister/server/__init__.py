"""The Control Room web service (ADR 0006). Needs `pip install magister[server]`.

`magister.server.config` has no web dependency (token hashing, config, bind checks); the app
itself is `magister.server.app.create_app`.
"""
