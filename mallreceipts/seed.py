"""Create the two test shops and their API tokens. Safe to run more than once.

    python seed.py            create or refresh the test shops
    python seed.py --reset    also delete all products and receipts (fresh demo)
"""
import sys

import store

if __name__ == "__main__":
    store.seed(reset="--reset" in sys.argv[1:])
    print("Test data ready.")
    for name, plan, token in store.DEMO_TENANTS:
        print(f"  {name:<18} plan={plan:<8} token={token}")
