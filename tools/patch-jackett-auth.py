"""Apply the reviewed session fixes to the pinned Jackett v0.24.2985 source."""
from pathlib import Path
import sys

root = Path(sys.argv[1])


def replace(path, old, new):
    file = root/path
    text = file.read_text()
    assert text.count(old) == 1, (path, old)
    file.write_text(text.replace(old, new))


rutracker = 'src/Jackett.Common/Indexers/Definitions/RuTracker.cs'
replace(rutracker,
        '                configData.CookieHeader.Value = null;\n                var response = await RequestWithCookiesAsync(LoginUrl);',
        '''                // Setup must not log out an already configured indexer.
                // Keep the anonymous captcha session separate from CookieHeader.
                var response = await webclient.GetResultAsync(new WebRequest
                {
                    Url = LoginUrl, Type = RequestType.GET, Cookies = "", Encoding = Encoding
                });
                configData.CaptchaCookie.Value = response.Cookies;
                _capSid = null;
                _capCodeField = null;''')
replace(rutracker,
        '                    var captchaImage = await RequestWithCookiesAsync(captchaimg.GetAttribute("src"));',
        '''                    var captchaImage = await webclient.GetResultAsync(new WebRequest
                    {
                        Url = captchaimg.GetAttribute("src"), Type = RequestType.GET,
                        Cookies = configData.CaptchaCookie.Value, Encoding = Encoding
                    });''')
replace(rutracker,
        '            if (!string.IsNullOrWhiteSpace(_capSid))',
        '''            // An automatic background login must not consume the user's captcha.
            var loginCookies = CookieHeader;
            if (configJson != null && !string.IsNullOrWhiteSpace(_capSid))''')
replace(rutracker,
        '                pairs.Add("cap_sid", _capSid);',
        '''                loginCookies = configData.CaptchaCookie.Value ?? CookieHeader;
                pairs.Add("cap_sid", _capSid);''')
replace(rutracker,
        'RequestLoginAndFollowRedirect(LoginUrl, pairs, CookieHeader, true, null, LoginUrl, true)',
        'RequestLoginAndFollowRedirect(LoginUrl, pairs, loginCookies, true, null, LoginUrl, true)')
replace(rutracker,
        '''                    // re login
                    await ApplyConfiguration(null);''',
        '''                    // Limits and error pages also lack the username marker.
                    // They must not trigger a fresh login for a still valid session.
                    if (!results.ContentString.Contains("name=\\"login_username\\""))
                        throw new Exception("RuTracker returned an unexpected or limited search page; session retained");
                    await ApplyConfiguration(null);''')
replace(rutracker,
        '''        public override async Task<byte[]> Download(Uri link)
        {
            if (configData.UseMagnetLinks.Value''',
        '''        public override async Task<byte[]> Download(Uri link)
        {
            // Previously persisted proxy URLs still point at dl.php. Respect
            // magnet mode for those too, rather than spending the torrent quota.
            if (configData.UseMagnetLinks.Value && link.AbsolutePath.EndsWith("/dl.php"))
            {
                var topic = new UriBuilder(link);
                topic.Path = topic.Path.Substring(0, topic.Path.Length - "dl.php".Length) + "viewtopic.php";
                link = topic.Uri;
            }
            if (configData.UseMagnetLinks.Value''')

replace('src/Jackett.Server/Controllers/IndexerApiController.cs',
        '                if (null != baseIndexer)\n                    baseIndexer.ResetBaseConfig();',
        '''                // RuTracker may have completed login before its follow-up Test
                // failed. Do not erase that session on a transient Test failure.
                if (null != baseIndexer && CurrentIndexer.Id != "rutracker")
                    baseIndexer.ResetBaseConfig();''')

client = 'src/Jackett.Common/Utils/Clients/HttpWebClient2.cs'
replace(client, '        private HttpClient client;',
        '''        private HttpClient client;
        private readonly System.Threading.SemaphoreSlim requestLock = new System.Threading.SemaphoreSlim(1, 1);''')
replace(client,
        '        protected override async Task<WebResult> Run(WebRequest webRequest)\n        {',
        '''        protected override async Task<WebResult> Run(WebRequest webRequest)
        {
            // CookieContainer is cleared/refilled for each request. Never allow
            // another request to change it while this request is in flight.
            await requestLock.WaitAsync();
            try { return await RunSerialized(webRequest); }
            finally { requestLock.Release(); }
        }

        private async Task<WebResult> RunSerialized(WebRequest webRequest)
        {''')
print('Applied pinned Jackett session fixes')
