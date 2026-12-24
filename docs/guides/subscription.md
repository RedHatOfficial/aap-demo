---
type: Guide
title: Subscription
description: How to apply a developer subscription, sign in through AAP, or use a manifest.
tags: [subscription, license, manifest]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# Subscription

AAP installs and opens without a subscription, so you can skip this page until you need one. AAP won't add hosts
until it has one, and that includes registering [Fleet machines](addons.md).

Nothing is applied unless you choose to, because applying a subscription uses its capacity.

## Choose how to apply it

| Option | Best when |
| --- | --- |
| [Sign in through the AAP web page](#apply-it-in-the-aap-web-page) | You want to do it once, by hand |
| [Use your developer subscription](#use-your-developer-subscription) | You rebuild your personal demo and have an individual developer subscription |
| [Give `aap-demo` a manifest file](#apply-a-manifest-with-aap-demo) | You rebuild clusters often |

## Apply it in the AAP web page

Run `aap-demo status` for the address and admin password, and sign in. Go to **Settings** > **Subscription**, and
sign in with your Red Hat account, or upload a manifest. You can do this at any time.

## Use your developer subscription

For a local demo covered by your individual Red Hat developer subscription, run:

```bash
aap-demo deploy --auto-attach-subscription
```

The first time an unlicensed AAP is ready, enter your Red Hat username and password in the terminal.
The password prompt hides your input. AAP uses the login to find your subscriptions and keeps it for renewals.
When AAP returns one eligible developer subscription, the command saves your login in macOS Keychain,
Windows Credential Manager, or Linux Secret Service and asks AAP to attach that subscription.

Use the same flag after rebuilding the cluster. A saved login works without a terminal. With no saved login,
run the first deploy interactively. An already licensed AAP keeps its subscription.

If the credential store is locked or unavailable, unlock it or use a manifest. If AAP finds no eligible
developer subscription or several different ones, open **Settings** > **Subscription** to choose one yourself.
The deployment can still finish. Use the developer flag on its own, including when a manifest is already saved.

### Unlock a Linux keyring

Linux Secret Service must be running with its default collection unlocked before `aap-demo` can read a saved login.
If you have a desktop, open **Passwords and Keys** (Seahorse), select the **Login** keyring, and unlock it. Then
rerun the deployment.

For a CLI-only or headless session, use the terminal procedure below. Run it as the same user that runs `aap-demo`,
without `sudo`, in the shell where you will run the deployment:

```bash
read -rsp "Login keyring password: " AAP_KEYRING_PASSWORD
echo
printf '%s' "$AAP_KEYRING_PASSWORD" |
  gnome-keyring-daemon --daemonize --replace --unlock --components=secrets
unset AAP_KEYRING_PASSWORD
```

Check that the collection is unlocked:

```bash
busctl --user get-property \
  org.freedesktop.secrets \
  /org/freedesktop/secrets/collection/login \
  org.freedesktop.Secret.Collection Locked
```

The expected result is `b false`. If `gnome-keyring-daemon` is not installed, install the `gnome-keyring` and
`libsecret` packages using your distribution's package manager. The `--replace` option replaces the user keyring
daemon it discovers, which can briefly affect other applications using that daemon.

To remove your Red Hat login from this computer, run:

```bash
aap-demo config --clear-credentials
```

This clears the local copy. AAP manages its own stored login and the attached subscription under
**Settings** > **Subscription**. If you previously used the older Bash command, its plaintext
`~/.aap-demo/redhat-subscription-credentials` file is separate. You can remove it yourself when you stop using it.

## Get a manifest

A manifest is a `.zip` file holding your subscription. You need an account with an AAP subscription.

1. Open [Subscription Allocations](https://access.redhat.com/management/subscription_allocations).
2. Click **New Subscription Allocation**, give it a name, and pick the newest **Satellite** type.
3. Open it, go to **Subscriptions** > **Add Subscriptions**, and enter a quantity on an AAP subscription that is
   **active today**.
4. Go to **Details** and click **Export Manifest**.

The quantity is how many hosts the manifest covers. Whatever you assign can't be used elsewhere in your organization
until you remove it, so ask first if the subscription is shared.

The **Manifests** page on `console.redhat.com` won't work for this. It can't add subscriptions to a manifest.

## Apply a manifest with aap-demo

Save the file in `~/.config/aap-demo/`. Keep the name it downloaded with, and keep it private:

```bash
mkdir -p ~/.config/aap-demo
cp ~/Downloads/manifest_*.zip ~/.config/aap-demo/
chmod 600 ~/.config/aap-demo/manifest_*.zip
```

Then deploy. This also works on an AAP that is already running:

```bash
aap-demo deploy
```

`deploy` applies a found manifest without asking, because saving it was your explicit choice.
Attaching uses capacity from your subscription, and an AAP that already has a subscription is
left alone.

To keep `deploy` from applying it, opt out:

```bash
aap-demo config set auto-license false
```

`--no-auto-license` opts out of one deploy, and `AAP_DEMO_AUTO_LICENSE=false` opts out of the
environment. With auto-licensing off, `deploy` asks first in a terminal, and the answer defaults
to no. With no terminal to ask in, or with `--yes`, it leaves AAP as it is and tells you how to
apply the manifest. Existing scripts can still pass `--auto-license` to enable automatic application
for one run, including when a saved setting disables it. If AAP cannot confirm its license status,
the command leaves the subscription unchanged.

### Where aap-demo looks

`aap-demo` uses the first of these that it finds. It only reads the file, and never moves or copies it.

1. `--manifest PATH`
2. The `AAP_DEMO_MANIFEST` environment variable
3. The saved path, from `aap-demo config set manifest PATH`
4. The newest `manifest*.zip` in `~/.config/aap-demo/`
5. The newest `manifest*.zip` in `~/.local/state/aap-demo/`
6. The newest `manifest*.zip` in `~/.aap-demo/`, the older command's folder

An AAP that already has a subscription is left alone. Delete the `.zip` from your Downloads folder afterward: it is
a credential, so don't commit it or share it.

## If it doesn't work

| What you see | What to do |
| --- | --- |
| `Invalid subscription` | Check that the manifest holds a subscription active today. One that starts later is rejected. Export a new one. |
| `You can't add subscriptions` on the Manifests page | Use [Subscription Allocations](#get-a-manifest) instead. |
| `AAP has no subscription, so it can't register Fleet hosts` | Apply a subscription, then run `aap-demo enable fleet` again. Or use `aap-demo enable fleet --no-import`. |

A problem with a manifest shows as a warning. `deploy` still finishes, because AAP works without one.
