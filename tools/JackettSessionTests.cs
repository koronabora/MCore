using System;
using System.Linq;
using System.Net;
using System.Text;
using System.Threading.Tasks;
using Jackett.Common.Indexers.Definitions;
using Jackett.Common.Models;
using Jackett.Common.Utils.Clients;
using Jackett.Server.Controllers;
using Jackett.Test.TestHelpers;
using Newtonsoft.Json.Linq;
using NLog;
using NUnit.Framework;
using WebRequest = Jackett.Common.Utils.Clients.WebRequest;

namespace Jackett.Test.Common.Indexers
{
    public class JackettSessionTests
    {
        private class Client : TestWebClient
        {
            public bool UsedCaptcha;
            public bool MagnetPage;
            public string LastUrl;
            public override Task<WebResult> GetResultAsync(WebRequest request)
            {
                LastUrl = request.Url;
                string html;
                if (MagnetPage)
                    html = "<table class=\"attach\"><tr><td><a class=\"magnet-link\" href=\"magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\">magnet</a></td></tr></table>";
                else if (request.Type == RequestType.POST)
                {
                    UsedCaptcha = request.PostData.Any(x => x.Key == "cap_sid");
                    html = "<span id=\"logged-in-username\">user</span>";
                }
                else
                    html = "<img src=\"https://static.rutracker.cc/captcha/test.jpg\">" +
                           "<input name=\"cap_sid\" value=\"sid\"><input name=\"cap_code_test\">";
                return Task.FromResult(new WebResult {
                    Status = HttpStatusCode.OK, Request = request,
                    ContentBytes = Encoding.UTF8.GetBytes(html), Cookies = "bb_session=anonymous;"
                });
            }
        }

        private class Tracker : Jackett.Common.Indexers.Definitions.RuTracker
        {
            public Tracker(Client client) : base(null, client, LogManager.GetCurrentClassLogger(), null, new TestCacheService())
            {
                CookieHeader = "bb_session=working;";
                IsConfigured = true;
            }
            public string Session => CookieHeader;
            public override void SaveConfig() { }
        }

        [Test]
        public async Task OpeningSetupPreservesWorkingSessionAndBackgroundLoginDoesNotConsumeCaptcha()
        {
            Encoding.RegisterProvider(CodePagesEncodingProvider.Instance);
            var client = new Client();
            var tracker = new Tracker(client);
            await tracker.GetConfigurationForSetup();
            Assert.AreEqual("bb_session=working;", tracker.Session);
            Assert.IsTrue(tracker.IsConfigured);
            await tracker.ApplyConfiguration(null);
            Assert.IsFalse(client.UsedCaptcha);
            await tracker.ApplyConfiguration(new JArray());
            Assert.IsTrue(client.UsedCaptcha);
        }

        [Test]
        public async Task MagnetModeAlsoHandlesPreviouslySavedTorrentDownloadLinks()
        {
            Encoding.RegisterProvider(CodePagesEncodingProvider.Instance);
            var client = new Client { MagnetPage = true };
            var tracker = new Tracker(client);
            tracker.LoadValuesFromJson(JArray.Parse("[{\"id\":\"usemagnetlinks\",\"value\":true}]"));
            var data = await tracker.Download(new Uri("https://rutracker.org/forum/dl.php?t=123"));
            Assert.AreEqual("https://rutracker.org/forum/viewtopic.php?t=123", client.LastUrl);
            StringAssert.StartsWith("magnet:?", Encoding.UTF8.GetString(data));
        }

        [Test]
        public void FollowUpTestFailureDoesNotEraseCompletedLogin()
        {
            Encoding.RegisterProvider(CodePagesEncodingProvider.Instance);
            var tracker = new Tracker(new Client());
            var controller = new IndexerApiController(null, null, new TestCacheService(), LogManager.GetCurrentClassLogger())
            {
                CurrentIndexer = tracker
            };
            // A missing test service injects a failure after ApplyConfiguration completed.
            Assert.ThrowsAsync<NullReferenceException>(() => controller.UpdateConfig(Array.Empty<Jackett.Common.Models.DTO.ConfigItem>()));
            Assert.IsTrue(tracker.IsConfigured);
            Assert.IsNotEmpty(tracker.Session);
        }
    }
}
