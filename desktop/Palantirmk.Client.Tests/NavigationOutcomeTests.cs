using Xunit;

namespace Palantirmk.Client.Tests;

public class NavigationOutcomeTests
{
    private static readonly NavigationFacts Failed = new(IsSuccess: false);

    private static void Expect(NavigationOutcome expected, NavigationFacts facts) =>
        Assert.Equal(expected, NavigationPolicy.Explain(facts));

    [Fact]
    public void SuccessShowsThePage() =>
        Expect(NavigationOutcome.Loaded, new NavigationFacts(IsSuccess: true, HttpStatusCode: 200));

    [Fact]
    public void UnreachableServerIsNoConnection() =>
        Expect(NavigationOutcome.NoConnection, Failed);

    [Fact]
    public void LostServerIsReportedEvenAfterAPageWasShown() =>
        Expect(NavigationOutcome.NoConnection, Failed with { PageAlreadyShown = true });

    [Fact]
    public void DownloadIsNotAnError() =>
        Expect(NavigationOutcome.Ignored, Failed with { BecameDownload = true, PageAlreadyShown = true });

    [Fact]
    public void VideoInTheBuiltInPlayerIsNotAnError() =>
        Expect(NavigationOutcome.Loaded, Failed with { Aborted = true, HttpStatusCode = 200 });

    [Fact]
    public void AbortWithoutAnAnswerMayStillBecomeADownload() =>
        Expect(NavigationOutcome.MaybeDownload, Failed with { Aborted = true, PageAlreadyShown = true });

    [Fact]
    public void AbortWithoutAnAnswerOrADownloadIsNoConnection() =>
        Expect(NavigationOutcome.NoConnection, Failed with { Aborted = true, WaitedForDownload = true });

    [Fact]
    public void ReplacedNavigationIsNotAnError() =>
        Expect(NavigationOutcome.Ignored, Failed with { IsLatest = false });

    [Fact]
    public void BlockedLinkKeepsTheOpenPage() =>
        Expect(NavigationOutcome.Ignored, Failed with { BlockedByClient = true, PageAlreadyShown = true });

    [Fact]
    public void RedirectAwayOnFirstLoadIsExplained() =>
        Expect(NavigationOutcome.LeftServer, Failed with { BlockedByClient = true });

    [Fact]
    public void RejectedCertificateIsExplained() =>
        Expect(NavigationOutcome.CertificateChanged, Failed with { CertificateRejected = true });

    [Theory]
    [InlineData(404)]
    [InlineData(502)]
    public void HttpErrorIsNotLostConnection(int status) =>
        Expect(NavigationOutcome.ServerError, Failed with { HttpStatusCode = status });

    [Fact]
    public void StoppedLoadingKeepsTheOpenPage() =>
        Expect(NavigationOutcome.Ignored, Failed with { Canceled = true, PageAlreadyShown = true });

    [Fact]
    public void StoppedFirstLoadDoesNotLeaveAnEmptyWindow() =>
        Expect(NavigationOutcome.NoConnection, Failed with { Canceled = true });
}
