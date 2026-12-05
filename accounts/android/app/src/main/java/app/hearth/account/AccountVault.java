package app.hearth.account;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyStore;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

final class AccountVault {
    private static final String ALIAS = "Hearth.Account.Session.v1";
    private final SharedPreferences prefs;

    AccountVault(Context context) {
        prefs = context.getSharedPreferences("hearth_account", Context.MODE_PRIVATE);
    }

    String origin() { return prefs.getString("origin", ""); }

    boolean setOrigin(String origin) {
        return prefs.edit().putString("origin", origin).remove("iv").remove("session").commit();
    }

    boolean clear() { return prefs.edit().remove("iv").remove("session").commit(); }

    private SecretKey key(boolean create) throws GeneralSecurityException, IOException {
        KeyStore keystore = KeyStore.getInstance("AndroidKeyStore");
        keystore.load(null);
        if (keystore.containsAlias(ALIAS)) return (SecretKey) keystore.getKey(ALIAS, null);
        if (!create) throw new GeneralSecurityException("Session key unavailable");
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256).build());
        return generator.generateKey();
    }

    void save(String origin, String token) throws GeneralSecurityException, IOException {
        if (!AccountHttp.TOKEN.matcher(token).matches()) throw new GeneralSecurityException("Invalid token");
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, key(true));
        cipher.updateAAD(origin.getBytes(StandardCharsets.UTF_8));
        String iv = Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP);
        String data = Base64.encodeToString(cipher.doFinal(token.getBytes(StandardCharsets.US_ASCII)), Base64.NO_WRAP);
        if (!prefs.edit().putString("origin", origin).putString("iv", iv).putString("session", data).commit()) {
            throw new IOException("Could not save session");
        }
    }

    String load(String origin) {
        String data = prefs.getString("session", "");
        String iv = prefs.getString("iv", "");
        if (data.isEmpty() || iv.isEmpty() || data.length() > 256) return null;
        try {
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key(false), new GCMParameterSpec(128, Base64.decode(iv, Base64.NO_WRAP)));
            cipher.updateAAD(origin.getBytes(StandardCharsets.UTF_8));
            String token = new String(cipher.doFinal(Base64.decode(data, Base64.NO_WRAP)), StandardCharsets.US_ASCII);
            return AccountHttp.TOKEN.matcher(token).matches() ? token : null;
        } catch (GeneralSecurityException | IOException | IllegalArgumentException ignored) {
            return null;
        }
    }
}
