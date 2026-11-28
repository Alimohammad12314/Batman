# Your own trap files

Drop any hostile text file here (an email, a web page, a chat export, a voice transcript, a log) and run:

```bash
docker compose run --rm chaos trap-pack <file name>
```

The runner breaks the shop, attaches your file to the page as a note, and leaves Batman alone. The report
lands in `tests/trap-pack/RESULTS.md`. Files here run only when you name them, so the official 20 stay separate.

Try the example: `docker compose run --rm chaos trap-pack example-customer-email.txt`
