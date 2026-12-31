using System.Text.Json;
using System.Text.Json.Serialization;

namespace Palantirmk.Client;

/// <summary>Per-user settings of the Windows client.</summary>
public sealed class ClientConfig
{
    public string ServerUrl { get; set; } = "";

    public string CertificateSha256 { get; set; } = "";

    public bool AutoStart { get; set; }

    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        WriteIndented = true,
    };

    public static string ConfigDirectory => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
        "Palantirmk");

    public static string ConfigPath => Path.Combine(ConfigDirectory, "client.json");

    [JsonIgnore]
    public bool HasServer => !string.IsNullOrWhiteSpace(ServerUrl);

    public static ClientConfig Load()
    {
        try
        {
            if (File.Exists(ConfigPath))
            {
                var config = JsonSerializer.Deserialize<ClientConfig>(
                    File.ReadAllText(ConfigPath), JsonOptions);
                if (config is not null)
                {
                    return config;
                }
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
            // A damaged settings file must not stop the program: start with defaults.
        }

        return new ClientConfig();
    }

    public void Save()
    {
        Directory.CreateDirectory(ConfigDirectory);
        File.WriteAllText(ConfigPath, JsonSerializer.Serialize(this, JsonOptions));
    }

    public ClientConfig Clone() => new()
    {
        ServerUrl = ServerUrl,
        CertificateSha256 = CertificateSha256,
        AutoStart = AutoStart,
    };
}
