using Xunit;

namespace Palantirmk.Client.Tests;

public class ServerProbeTests
{
    [Theory]
    [InlineData("192.168.1.50", "https://192.168.1.50:8971/")]
    [InlineData("192.168.1.50:4443", "https://192.168.1.50:4443/")]
    [InlineData("https://192.168.1.50:8971/login", "https://192.168.1.50:8971/")]
    public void NormalizesOperatorInput(string input, string expected) =>
        Assert.Equal(expected, ServerProbe.NormalizeServerUrl(input));

    [Theory]
    [InlineData("https://user:pass@192.168.1.50:8971/")]
    [InlineData("https://user@192.168.1.50")]
    public void DropsCredentialsFromAddress(string input)
    {
        var url = ServerProbe.NormalizeServerUrl(input);

        Assert.NotNull(url);
        Assert.DoesNotContain('@', url);
        Assert.Equal("https://192.168.1.50:8971/", url);
    }
}
