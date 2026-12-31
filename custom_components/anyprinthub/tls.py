"""TLS policy for the future native MQTT session only.

Anycubic signs its broker and client certificates with SHA-1. OpenSSL rejects
those at security levels 1 and 2, so this one context uses level 0. Never reuse
it for HTTPS or any other host.
"""

from os import PathLike
import ssl


def mqtt_context(
    ca: str | PathLike[str], certificate: str | PathLike[str], key: str | PathLike[str]
) -> ssl.SSLContext:
    """Accept SHA-1 signatures but still require the pinned CA, validity and hostname.

    Reads files, so call it from an executor. AnyPrintHub ships no certificates or keys.
    """
    # PROTOCOL_TLS_CLIENT enables CERT_REQUIRED and check_hostname and loads no system
    # CAs. create_default_context would add VERIFY_X509_STRICT, which the vendor CA
    # fails because it lacks KeyUsage.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # Level 0 must be set before loading the SHA-1 client certificate.
    context.set_ciphers("DEFAULT:!aNULL:!eNULL:!PSK:!SRP:@SECLEVEL=0")
    context.load_verify_locations(ca)
    context.load_cert_chain(certificate, key)
    return context
