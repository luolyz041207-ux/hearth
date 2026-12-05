package app.hearth.account;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.regex.Pattern;

/** The native clients use bearer tokens, never cookies or browser-origin privileges. */
final class AccountHttp {
    static final Pattern TOKEN = Pattern.compile("[A-Za-z0-9_-]{43}");
    private static final int LIMIT = 8192;

    static String origin(String input, boolean localPreview) {
        URI uri = URI.create(input.trim());
        String scheme = uri.getScheme();
        String host = uri.getHost();
        String path = uri.getRawPath();
        if (host == null || uri.getRawUserInfo() != null || uri.getRawQuery() != null || uri.getRawFragment() != null
                || (path != null && !path.isEmpty() && !path.equals("/")) || uri.getPort() == 0 || uri.getPort() > 65535
                || !("https".equalsIgnoreCase(scheme)
                     || (localPreview && "http".equalsIgnoreCase(scheme) && "127.0.0.1".equals(host)))) {
            throw new IllegalArgumentException("Invalid account service origin");
        }
        int port = uri.getPort();
        return scheme.toLowerCase(Locale.ROOT) + "://" + host.toLowerCase(Locale.ROOT)
                + (port == -1 || (port == 443 && scheme.equalsIgnoreCase("https")) ? "" : ":" + port);
    }

    enum Action {
        LOGIN("login", true), REGISTER("register", true), ME("me", false),
        LOGOUT("logout", true), LOGOUT_ALL("logout-all", true);

        final String path;
        final boolean post;
        Action(String path, boolean post) { this.path = path; this.post = post; }
    }

    static final class Result {
        final int status;
        final String body;
        Result(int status, String body) { this.status = status; this.body = body; }
    }

    static Result call(String origin, Action action, String json, String token) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) URI.create(origin + "/v1/auth/" + action.path)
                .toURL().openConnection();
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(10000);
            connection.setReadTimeout(12000);
            connection.setUseCaches(false);
            connection.setRequestProperty("Accept", "application/json");
            if (token != null && TOKEN.matcher(token).matches()) {
                connection.setRequestProperty("Authorization", "Bearer " + token);
            }
            if (action.post) {
                byte[] data = (json == null ? "{}" : json).getBytes(StandardCharsets.UTF_8);
                connection.setRequestMethod("POST");
                connection.setDoOutput(true);
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                connection.setFixedLengthStreamingMode(data.length);
                try (OutputStream stream = connection.getOutputStream()) {
                    stream.write(data);
                }
            }
            int status = connection.getResponseCode();
            if (status >= 300 && status < 400) return new Result(status, "");
            try (InputStream stream = status < 400 ? connection.getInputStream() : connection.getErrorStream()) {
                if (stream == null) return new Result(status, "");
                ByteArrayOutputStream result = new ByteArrayOutputStream();
                byte[] buffer = new byte[1024];
                int count;
                while ((count = stream.read(buffer)) != -1) {
                    if (result.size() + count > LIMIT) throw new IOException("Account response too large");
                    result.write(buffer, 0, count);
                }
                return new Result(status, result.toString(StandardCharsets.UTF_8.name()));
            }
        } finally {
            connection.disconnect();
        }
    }
}
