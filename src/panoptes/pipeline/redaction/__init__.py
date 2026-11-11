"""The rules behind `panoptes.pipeline.redact`, one kind of secret to a module.

`text` holds the marker and what every rule shares for reading text; `words` the word lists and
the classification of key names; `shapes` the secrets recognisable on their own (private key
blocks, provider tokens, webhook paths, credentials in URLs); `schemes` a credential announced
by a word (`Bearer`, `Basic`, SMTP `AUTH`, a sensitive word before a long token); `commands`
the flags of logged command lines; `markup` XML and HTML; `pairs` a key, a separator and a
value; `containers` what a value can hold when it is not one scalar (objects, lists, YAML
blocks, cookies). `panoptes.pipeline.redact` runs them in order.
"""
