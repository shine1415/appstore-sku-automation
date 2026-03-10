# In-App Purchase Key Setup (Promotional Offer Signatures)

Promotional offer purchases in StoreKit require a server-side signature signed with your **In-App Purchase key** (not the App Store Connect API key).

## 1. Create the In-App Purchase key

1. Open App Store Connect.
2. Go to **Users and Access** -> **Integrations** -> **In-App Purchase**.
3. Create a new key and download the `.p8` file.
4. Store it securely (password manager + secrets vault). Apple only lets you download it once.

## 2. Add key values to config

Set in `config.json` or `.env`:

- `in_app_purchase.key_id`
- `in_app_purchase.issuer_id`
- `in_app_purchase.private_key_path`

Example `.env`:

```bash
IAP_KEY_ID=ABCDE12345
IAP_ISSUER_ID=00000000-1111-2222-3333-444444444444
IAP_PRIVATE_KEY_PATH=./SubscriptionKey_ABCDE12345.p8
```

## 3. Generate signature with script

```bash
python appstore_sku_automation.py \
  --config config.json \
  --generate-promotional-signature \
  --bundle-id com.dua.app \
  --product-id com.dua.premium.1month \
  --offer-id REACTIVATE_MONTHLY_50 \
  --application-username user_123
```

Output includes:

- `keyId`
- `issuerId`
- `nonce`
- `timestamp`
- `signature`

Pass these to StoreKit purchase APIs when applying promotional offers.

## 4. Security checklist

- Never commit `.p8` keys to Git.
- Rotate keys periodically.
- Restrict access to production secrets.
- Log only key IDs, never private key content.
- Keep signature generation server-side only.
