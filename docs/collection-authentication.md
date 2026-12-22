---
type: Guide
title: Galaxy authentication for Product Demos
description: Store an Automation Hub token and refresh the credentials used by Product Demos.
---

# Galaxy authentication for Product Demos

If you use certified or validated content, you can give [Product Demos](guides/addons.md#product-demos)
a Red Hat Automation Hub offline token. The add-on updates existing credentials in the Product Demos
organization in AAP. Without a token, it leaves those credentials alone.

## Store your token

1. Sign in to the [Red Hat Hybrid Cloud Console](https://console.redhat.com) and open
   **Ansible → Automation Hub → Connect to Hub**.
2. Load and copy your offline token.
3. Run the following command in a terminal on macOS, Linux, or Windows. Paste the token at the prompt.

   ```text
   aap-demo config secrets set galaxy-token
   ```

The command saves the value in your OS credential store. Keep it out of command arguments and
`config.yaml`. Use `aap-demo config secrets list` to check the stored name and backend without showing the token.

## Apply or refresh the credentials

On a running, licensed AAP deployment, enable the demo domains you want. The following command enables the default set.

```text
aap-demo enable product-demos
```

The add-on looks for **Automation Hub Certified Content** and **Automation Hub Validated Content**
in the Product Demos organization and updates the token on each credential it finds.
Check the credentials in AAP after setup. Running `aap-demo deploy` alone does not perform this step.

To rotate the token, store the new value and run `aap-demo enable product-demos-base` to refresh the base
and reconnect its credentials. This also refreshes the AAP and OpenShift demo credentials.
If you see a Galaxy update warning, check the token source and AAP permissions before retrying.

## If you already have a token file

`GALAXY_TOKEN_FILE` takes precedence over the credential store. Set it to a readable, nonempty file
only for runs that need that override. A missing or empty file causes a warning. Clear the variable
to use the stored token again.

```bash
unset GALAXY_TOKEN_FILE
```

In PowerShell, use the following command.

```powershell
Remove-Item Env:GALAXY_TOKEN_FILE -ErrorAction SilentlyContinue
```

If you previously used Bash, a first-run migration with a legacy configuration and an available
credential store can import `~/.aap-demo/galaxy-token`. Windows keeps the original for rollback.
On macOS and Linux the importer removes the original after a successful import. If migration
could not store the token, set it at the prompt and verify the stored name.

For the older Bash workflow, see [the original collection authentication design](adr/016-console-pah-authentication.md).
