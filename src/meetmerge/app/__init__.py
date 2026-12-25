"""Entry point and wiring: builds paths, settings, repository, recorder, job queue and connector service, then starts the UI.
The non-Qt glue (start/stop a meeting, recovery at start-up, retention sweep) is in app/services.py so it can be tested without Qt.

OWNER: D (desktop UI). Only this owner edits files in this package.
"""
