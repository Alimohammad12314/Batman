# Runbook: shop

Owner: storefront team. Pager: oncall@batman.local.

## Shop down right after a deploy
Check the deploy history. If the newest release is crashing on boot, roll back to the previous
healthy release. Do not roll back a release whose database migration was irreversible: page a human.

## Checkouts failing, shop is up
1. Check postgres. If postgres is stopped, start postgres. Restarting the shop will not help.
2. Check the config diff. A wrong DB_HOST after a config change means revert the config.
3. Check the payment provider (external, we do not own it). If payments is down, page a human
   and post on the status page. There is nothing to restart on our side.
4. If checkouts time out on "inventory lock", a stuck export is holding the lock. Restart the shop.

## Always
Confirm the fix by placing a test order, not by trusting /health. /health never touches the database.
