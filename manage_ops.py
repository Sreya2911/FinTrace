"""Provision a local FinTrace organization identity without exposing admin APIs."""
import argparse
from getpass import getpass
from pathlib import Path

from ops_store import migrate, provision, transaction
from payout_schemas import identifier


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("organization")
    parser.add_argument("username")
    parser.add_argument("role", choices=("requester", "approver", "finance"))
    args = parser.parse_args()
    organization = identifier(args.organization, "Organization")
    username = identifier(args.username, "Username")
    password = getpass("New account password: ")
    if password != getpass("Confirm new account password: "):
        parser.error("Passwords differ")
    migrate(args.db)
    with transaction(args.db, write=True) as conn:
        provision(conn, organization, username, args.role, password)
    print("Account provisioned.")


if __name__ == "__main__":
    main()
