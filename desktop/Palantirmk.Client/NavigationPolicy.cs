namespace Palantirmk.Client;

/// <summary>What to do with an address the page wants to open.</summary>
public enum LinkAction
{
    /// <summary>The configured server: opens inside the client window.</summary>
    OpenInside,

    /// <summary>Another http or https site: opens in the default browser.</summary>
    OpenInBrowser,

    /// <summary>Anything else (file:, ms-*, javascript:, ...): never opened.</summary>
    Block,
}

/// <summary>How a top-level navigation ended, as far as the operator is concerned.</summary>
public enum NavigationOutcome
{
    /// <summary>A page is shown.</summary>
    Loaded,

    /// <summary>Nothing to report: the page that was open is still there.</summary>
    Ignored,

    /// <summary>
    /// Either a download or a lost connection: WebView2 reports the end of the
    /// navigation first and the download a moment later.
    /// </summary>
    MaybeDownload,

    /// <summary>The server presented a certificate the client does not trust.</summary>
    CertificateChanged,

    /// <summary>The server answered with an HTTP error.</summary>
    ServerError,

    /// <summary>The server sent the window to an address the client does not open.</summary>
    LeftServer,

    /// <summary>The server could not be reached.</summary>
    NoConnection,
}

/// <summary>Facts about a finished navigation, free of WebView2 types.</summary>
public readonly record struct NavigationFacts(
    bool IsSuccess,
    int HttpStatusCode = 0,
    bool IsLatest = true,
    bool Canceled = false,
    bool Aborted = false,
    bool BecameDownload = false,
    bool WaitedForDownload = false,
    bool BlockedByClient = false,
    bool CertificateRejected = false,
    bool PageAlreadyShown = false);

/// <summary>Decides which addresses may open and what a failed navigation means.</summary>
public static class NavigationPolicy
{
    public static LinkAction Classify(string? address, string? serverUrl)
    {
        if (!Uri.TryCreate(address, UriKind.Absolute, out var target)
            || (target.Scheme != Uri.UriSchemeHttp && target.Scheme != Uri.UriSchemeHttps)
            || string.IsNullOrEmpty(target.Host))
        {
            return LinkAction.Block;
        }

        return IsSameOrigin(target, serverUrl) ? LinkAction.OpenInside : LinkAction.OpenInBrowser;
    }

    /// <summary>
    /// Frames follow the same rule, except that a page may fill its own frame
    /// (about:blank and srcdoc). A frame never opens the browser by itself.
    /// </summary>
    public static bool IsFrameAllowed(string? address, string? serverUrl) =>
        address is "about:blank" or "about:srcdoc"
        || Classify(address, serverUrl) == LinkAction.OpenInside;

    public static bool IsServerAddress(string? address, string? serverUrl) =>
        Classify(address, serverUrl) == LinkAction.OpenInside;

    public static NavigationOutcome Explain(NavigationFacts facts)
    {
        if (facts.IsSuccess)
        {
            return NavigationOutcome.Loaded;
        }

        // A newer navigation replaced this one and will report its own result.
        // A download leaves the open page where it was.
        if (!facts.IsLatest || facts.BecameDownload)
        {
            return NavigationOutcome.Ignored;
        }

        if (facts.BlockedByClient)
        {
            return facts.PageAlreadyShown ? NavigationOutcome.Ignored : NavigationOutcome.LeftServer;
        }

        if (facts.CertificateRejected)
        {
            return NavigationOutcome.CertificateChanged;
        }

        // A video file opened by a plain link plays in the built-in player. WebView2
        // reports that as an aborted navigation with a good answer from the server.
        if (facts.Aborted && facts.HttpStatusCode is >= 200 and < 300)
        {
            return NavigationOutcome.Loaded;
        }

        if (facts.HttpStatusCode >= 400)
        {
            return NavigationOutcome.ServerError;
        }

        if (facts.Aborted && !facts.WaitedForDownload)
        {
            return NavigationOutcome.MaybeDownload;
        }

        return facts.Canceled && facts.PageAlreadyShown
            ? NavigationOutcome.Ignored
            : NavigationOutcome.NoConnection;
    }

    private static bool IsSameOrigin(Uri target, string? serverUrl) =>
        Uri.TryCreate(serverUrl, UriKind.Absolute, out var server)
        && target.Scheme == server.Scheme
        && target.Port == server.Port
        && string.Equals(target.IdnHost, server.IdnHost, StringComparison.OrdinalIgnoreCase);
}
