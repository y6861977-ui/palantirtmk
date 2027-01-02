using System.ComponentModel;
using System.Diagnostics;

namespace Palantirmk.Client;

/// <summary>Opens other sites in the default browser of the operator computer.</summary>
internal static class ExternalBrowser
{
    /// <summary>Starts the browser; tests replace it to see what would be opened.</summary>
    internal static Action<string> Launch { get; set; } = address =>
        Process.Start(new ProcessStartInfo(address) { UseShellExecute = true })?.Dispose();

    /// <summary>
    /// Opens http and https addresses only. Windows would run a program or a
    /// settings page for file:, ms-* and other schemes, so they never get here.
    /// </summary>
    public static void Open(string address)
    {
        if (!Uri.TryCreate(address, UriKind.Absolute, out var uri)
            || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps))
        {
            return;
        }

        try
        {
            Launch(uri.AbsoluteUri);
        }
        catch (Exception ex) when (ex is Win32Exception or InvalidOperationException or FileNotFoundException)
        {
        }
    }
}
