"""Local user administration; passwords are read interactively, never passed in argv."""
import argparse
import getpass
import re
from .app import passwords
from .config import Settings
from .store import Store


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('username')
    parser.add_argument('--role', choices=['admin', 'operator', 'viewer'], default='admin')
    args = parser.parse_args()
    settings = Settings()
    settings.validate()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', args.username):
        parser.error('Invalid username')
    password = getpass.getpass('New password (12+ characters): ')
    if len(password) < 12 or password != getpass.getpass('Confirm password: '):
        parser.error('Passwords must match and contain 12+ characters')
    store = Store(settings.database)
    with store.db() as db:
        db.execute('INSERT INTO users VALUES(?,?,?)', (args.username, passwords.hash(password), args.role))
    store.audit('local-cli', 'user.create', args.username)
    print('User created')


if __name__ == '__main__':
    main()
