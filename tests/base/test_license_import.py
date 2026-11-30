# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Univention GmbH

"""
Regression test for the Nubus license-import job.

Nubus 1.24.2 has a bug where the license-import job tries to write to a
read-only filesystem and fails. The license then never reaches LDAP.

The bootstrap creates a default "UCS Core Edition" license object.
So the test compares the license which the deployment was given to import,
held in the Secret `<release>-license-import`, with the license object in LDAP.
Every attribute of the supplied license has to be present in LDAP with identical values.
LDAP may carry additional attributes, e.g. the usage counters.
Failure messages name the differing attributes but never print their values.
Only the key ID is shown, masked to its first six characters followed by three stars,
so that the signature and the full key ID of a real license do not reach the job log.

Requires a deployment which imports a license that differs from the default one.

The Helmfile in `nubus-helm/ci` does this via the toggle `toggles.licenseImport`
(on by default, values in `ci/license-import-values.yaml.gotmpl`), equal to:

    nubusLicenseImport:
      enabled: true
      license: <LDIF of the license>

Without the Secret `<release>-license-import` the test is skipped,
unless the environment variable `LICENSE_IMPORT_REQUIRED` is set
to a non-empty value other than "0" or "false".
Then, a missing Secret fails the test.
CI sets it for deployments which import a license,
so that a renamed Secret or a disabled import cannot make the test pass silently.
"""

import os
from base64 import b64decode

import ldap3.core.exceptions
import pytest
from kubernetes.client.exceptions import ApiException

from e2e.helm import add_release_prefix


def license_import_required() -> bool:
    return os.environ.get("LICENSE_IMPORT_REQUIRED", "").strip().lower() not in ("", "0", "false")


pytestmark = [
    pytest.mark.license_import,
    pytest.mark.acceptance_environment,
]


def parse_ldif_entry(ldif: str) -> tuple[str, dict[str, set[str]]]:
    """Parse a single LDIF entry into its DN and its attributes, keyed by lowercased name."""
    # Continuation lines start with exactly one space.
    lines: list[str] = []
    for line in ldif.splitlines():
        if line.startswith("#"):
            continue
        if line.startswith(" ") and lines:
            lines[-1] += line[1:]
        elif line.strip():
            lines.append(line)

    dn = None
    attributes: dict[str, set[str]] = {}
    for line in lines:
        name, _, value = line.partition(":")
        if value.startswith(":"):
            value = b64decode(value[1:].strip()).decode()
        else:
            value = value.strip()
        if name.lower() == "dn":
            dn = value
        else:
            attributes.setdefault(name.lower(), set()).add(value)
    assert dn, "The license given to the import job has no dn."
    return dn, attributes


def mask(value: str, visible: int = 6) -> str:
    """Shorten a secret-like value to its first characters followed by three stars."""
    return f"{value[:visible]}***"


def supplied_license(k8s, release_name) -> str:
    """Return the LDIF of the license given to the import job."""
    secret_name = add_release_prefix("license-import", release_name)
    try:
        secret = k8s.get_secret(secret_name)
    except ApiException as e:
        if e.status == 404:
            message = f'Secret "{secret_name}" not found, the license import is not enabled.'
            if license_import_required():
                pytest.fail(f"{message} LICENSE_IMPORT_REQUIRED is set, so the deployment has to import a license.")
            pytest.skip(message)
        raise
    return b64decode(secret.data["license"]).decode()


def test_supplied_license_is_loaded_into_ldap(k8s, release_name, ldap_primary, ldap_base_dn):
    supplied_dn, expected = parse_ldif_entry(supplied_license(k8s, release_name))

    # The import maps the license into the base DN of the domain.
    license_dn = f"cn={next(iter(expected['cn']))},cn=license,cn=univention,{ldap_base_dn}"
    try:
        loaded_raw = ldap_primary.get_entry(license_dn, list(expected))
    except ldap3.core.exceptions.LDAPNoSuchObjectResult:
        pytest.fail(f"No license object {license_dn} in LDAP, the license import did not succeed")
    loaded = {name: {value.decode() for value in values} for name, values in loaded_raw.items()}

    # The default license carries a different key ID. If it is still in LDAP, the
    # import did not replace it, even when other attributes happen to match.
    key_id = "univentionlicensekeyid"
    if key_id in expected and loaded.get(key_id, set()) != expected[key_id]:
        pytest.fail(
            f"The license in LDAP ({license_dn}) has the key ID "
            f"{[mask(value) for value in sorted(loaded.get(key_id, set()))]}, "
            f"but the supplied license has {[mask(value) for value in sorted(expected[key_id])]}. "
            "The default license is still in place, the license import did not succeed."
        )

    # Report attribute names only. The values, e.g. the signature, must not end up
    # in the job log. Only the key ID is shown, in masked form.
    differences = [name for name, values in sorted(expected.items()) if loaded.get(name, set()) != values]
    assert not differences, (
        f"The license in LDAP ({license_dn}) differs from the one supplied to the import "
        f"({supplied_dn}), the license import did not succeed. "
        f"Differing attributes: {', '.join(differences)}"
    )
