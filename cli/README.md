# ispconfig-rest-cli

Command line client for the [ISPConfig REST API](https://github.com/non7top/ispconfig-rest). It runs on any machine that
reaches the API; its commands are generated from the API's OpenAPI specification.

## Install

Debian and Ubuntu, from the same apt repository as the server package:

```sh
sudo apt-get install ispconfig-rest-cli
```

Anywhere with Python 3.10 or newer:

```sh
pipx install ispconfig-rest-cli
```

## Configure

Put the address and an API key (`ispconfig-rest key:create` on the server) in
`~/.config/ispconfig-rest-cli/config.ini` and make it private with `chmod 600`:

```ini
[default]
url = https://panel.example.com:8090
key = isp_xxxxxxxx
; cafile = /path/to/panel-ca.pem
```

`ISPC_REST_URL`, `ISPC_REST_KEY` and `ISPC_REST_CAFILE` override the `[default]` section. `--profile NAME` uses another
section and ignores those variables. The url must use https; plain http is accepted for localhost only. Redirects are not
followed, so the key goes to the configured host and nowhere else.

## Use

```sh
ispconfig-rest-cli --help                      # groups
ispconfig-rest-cli dns --help                  # commands of a group
ispconfig-rest-cli dns soa create --help       # parameters and fields

ispconfig-rest-cli dns soa list origin='exa*' --all
ispconfig-rest-cli dns soa create server_id=1 origin=example.com ns=ns1.example.com mbox=admin.example.com
ispconfig-rest-cli dns soa update 42 active=false
ispconfig-rest-cli dns soa delete 42
ispconfig-rest-cli dns soa create --data @zone.json
```

`name=value` is a query parameter on reads and deletes and a body field on writes. Use `name:=JSON` for arrays, objects
and null. Answers are printed as JSON; errors go to stderr with exit code 1 (2 for usage errors).

A route the client does not know (an extension, or a newer server) can be called directly:

```sh
ispconfig-rest-cli api GET /status
```
