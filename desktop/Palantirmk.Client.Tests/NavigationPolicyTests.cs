using Xunit;

namespace Palantirmk.Client.Tests;

public class NavigationPolicyTests
{
    private const string Server = "https://192.168.1.50:8971/";

    [Theory]
    [InlineData("https://192.168.1.50:8971/")]
    [InlineData("https://192.168.1.50:8971/review?id=1#front")]
    [InlineData("HTTPS://192.168.1.50:8971/login")]
    public void ServerPagesOpenInside(string address) =>
        Assert.Equal(LinkAction.OpenInside, NavigationPolicy.Classify(address, Server));

    [Theory]
    [InlineData("https://example.com/")]
    [InlineData("http://example.com/")]
    // The same computer, but not the configured address.
    [InlineData("http://192.168.1.50:8971/")]
    [InlineData("https://192.168.1.50/")]
    [InlineData("https://192.168.1.50:5000/")]
    // Addresses that only look like the server.
    [InlineData("https://192.168.1.50:8971@example.com/")]
    [InlineData("https://192.168.1.50.example.com:8971/")]
    public void OtherSitesOpenInBrowser(string address) =>
        Assert.Equal(LinkAction.OpenInBrowser, NavigationPolicy.Classify(address, Server));

    [Theory]
    [InlineData("file:///C:/folder/program.exe")]
    [InlineData(@"C:\folder\program.exe")]
    [InlineData(@"\\server\share\program.exe")]
    [InlineData("ms-settings:about")]
    [InlineData("ms-example:x")]
    [InlineData("javascript:void(0)")]
    [InlineData("data:text/html,x")]
    [InlineData("blob:https://192.168.1.50:8971/1")]
    [InlineData("about:blank")]
    [InlineData("mailto:a@example.com")]
    [InlineData("program.exe")]
    [InlineData("")]
    [InlineData(null)]
    public void OtherSchemesAreBlocked(string? address) =>
        Assert.Equal(LinkAction.Block, NavigationPolicy.Classify(address, Server));

    [Fact]
    public void DefaultPortAndHostCaseDoNotMatter() =>
        Assert.Equal(
            LinkAction.OpenInside,
            NavigationPolicy.Classify("https://NVR.local:443/live", "https://nvr.local/"));

    [Fact]
    public void NothingOpensInsideWithoutServer() =>
        Assert.Equal(LinkAction.OpenInBrowser, NavigationPolicy.Classify("https://example.com/", ""));

    [Theory]
    [InlineData("about:blank", true)]
    [InlineData("about:srcdoc", true)]
    [InlineData("https://192.168.1.50:8971/frame", true)]
    [InlineData("https://example.com/", false)]
    [InlineData("ms-settings:about", false)]
    public void FramesStayOnTheServer(string address, bool allowed) =>
        Assert.Equal(allowed, NavigationPolicy.IsFrameAllowed(address, Server));

    [Fact]
    public void BrowserNeverGetsOtherSchemes()
    {
        var opened = new List<string>();
        var launch = ExternalBrowser.Launch;
        ExternalBrowser.Launch = opened.Add;
        try
        {
            ExternalBrowser.Open("file:///C:/folder/program.exe");
            ExternalBrowser.Open("ms-settings:about");
            ExternalBrowser.Open(@"C:\folder\program.exe");
            ExternalBrowser.Open("https://example.com/a b");
        }
        finally
        {
            ExternalBrowser.Launch = launch;
        }

        Assert.Equal(["https://example.com/a%20b"], opened);
    }
}
