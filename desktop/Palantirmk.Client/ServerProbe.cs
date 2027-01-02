using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;

namespace Palantirmk.Client;

/// <summary>Result of checking that the server answers and reading its certificate.</summary>
public sealed record ProbeResult(
    bool Ok,
    string? NormalizedUrl,
    string? CertificateSha256,
    string Message);

/// <summary>Builds the server address and checks the server before the first connection.</summary>
public static class ServerProbe
{
    private const int DefaultPort = 8971;

    /// <summary>
    /// Turns what the operator typed (for example "192.168.1.50") into the
    /// server address used by the web interface ("https://192.168.1.50:8971/").
    /// </summary>
    public static string? NormalizeServerUrl(string input)
    {
        input = input.Trim();
        if (input.Length == 0)
        {
            return null;
        }

        var hasScheme = input.Contains("://", StringComparison.Ordinal);
        var withScheme = hasScheme ? input : "https://" + input;
        if (!Uri.TryCreate(withScheme, UriKind.Absolute, out var uri))
        {
            return null;
        }

        if (uri.Scheme != Uri.UriSchemeHttps && uri.Scheme != Uri.UriSchemeHttp)
        {
            return null;
        }

        if (string.IsNullOrEmpty(uri.Host))
        {
            return null;
        }

        var afterScheme = hasScheme ? input[(input.IndexOf("://", StringComparison.Ordinal) + 3)..] : input;
        var hostPart = afterScheme.Split('/', 2)[0];
        var hasExplicitPort = hostPart.Contains(':') && !hostPart.EndsWith(']');

        var builder = new UriBuilder(uri)
        {
            Path = "/",
            Query = "",
            Fragment = "",
            // Credentials in the address bring nothing here and break the
            // later requests, so an accidental "https://user:pass@host" input
            // must not end up stored in the settings.
            UserName = "",
            Password = "",
        };

        if (!hasExplicitPort)
        {
            builder.Port = DefaultPort;
        }

        return builder.Uri.GetLeftPart(UriPartial.Authority) + "/";
    }

    /// <summary>
    /// Sends one request to the server. Any HTTP answer proves the network path
    /// and the TLS certificate; a 401 answer is fine, the user logs in later.
    /// </summary>
    public static async Task<ProbeResult> ProbeAsync(string normalizedUrl, CancellationToken cancellationToken = default)
    {
        string? fingerprint = null;

        try
        {
            using var handler = new HttpClientHandler
            {
                // The server uses a self-signed certificate. We do not trust it
                // here, only read its fingerprint so the user confirms it once.
                ServerCertificateCustomValidationCallback = (_, certificate, _, _) =>
                {
                    if (certificate is not null)
                    {
                        fingerprint = ComputeFingerprint(certificate);
                    }

                    return true;
                },
                AllowAutoRedirect = false,
            };

            using var client = new HttpClient(handler)
            {
                Timeout = TimeSpan.FromSeconds(8),
            };

            using var response = await client.GetAsync(
                normalizedUrl + "api/version",
                HttpCompletionOption.ResponseHeadersRead,
                cancellationToken);

            if (fingerprint is null)
            {
                return new ProbeResult(
                    false,
                    normalizedUrl,
                    null,
                    "Сервер ответил, но без защищённого соединения HTTPS. Проверьте адрес.");
            }

            return new ProbeResult(
                true,
                normalizedUrl,
                fingerprint,
                "Сервер отвечает.");
        }
        catch (TaskCanceledException)
        {
            return new ProbeResult(
                false,
                normalizedUrl,
                fingerprint,
                "Сервер не ответил вовремя. Проверьте адрес и что мини-ПК включён в сети.");
        }
        catch (HttpRequestException)
        {
            return new ProbeResult(
                false,
                normalizedUrl,
                fingerprint,
                "Не удалось подключиться. Проверьте адрес, сеть и что мини-ПК включён.");
        }
    }

    public static string ComputeFingerprint(X509Certificate2 certificate) =>
        Convert.ToHexString(SHA256.HashData(certificate.RawData));
}
