<?php
$repo = '3117Lights';
$releaseInfo = json_decode((string) @file_get_contents(__DIR__ . '/pluginInfo.json'), true);
$pluginVersion = $releaseInfo['version'] ?? 'unknown';
$dataDir = $settings['mediaDirectory'] . "/plugindata/$repo";
$logFile = $settings['logDirectory'] . "/plugin-$repo.log";
$keyFile = "$dataDir/apikey";
$notice = '';
$noticeClass = 'alert-success';
$startHelper = false;

function listPlaylistNames($settings)
{
    $names = array();
    if ($d = @opendir($settings['playlistDirectory'])) {
        while (($file = readdir($d)) !== false) {
            if (preg_match('/\.json$/', $file)) {
                $names[] = preg_replace('/\.json$/', '', $file);
            }
        }
        closedir($d);
    }
    sort($names);
    return $names;
}

if ($_SERVER['REQUEST_METHOD'] === 'POST' && ($_POST['action'] ?? '') === 'start') {
    $startHelper = true;
    $notice = 'Helper start requested.';
} elseif ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $siteUrl = rtrim(trim($_POST['SiteUrl'] ?? ''), '/');
    $apiKey = trim($_POST['ApiKey'] ?? '');
    $backgroundPlaylist = trim($_POST['BackgroundPlaylist'] ?? '');
    $requestPlaylist = trim($_POST['RequestPlaylist'] ?? '');
    $showPlaylist = trim($_POST['ShowPlaylist'] ?? '');

    if (!preg_match('#^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?$#', $siteUrl)) {
        $notice = 'Site address must look like https://3117lights.com';
        $noticeClass = 'alert-danger';
    } elseif (isset($_POST['Enabled']) && $apiKey === '' && trim((string) @file_get_contents($keyFile)) === '') {
        $notice = 'Enter an FPP key before enabling the connection.';
        $noticeClass = 'alert-danger';
    } elseif ($backgroundPlaylist === '' || $requestPlaylist === '' || $showPlaylist === '') {
        $notice = 'Choose the show, background, and request playlists.';
        $noticeClass = 'alert-danger';
    } else {
        $saveOk = true;
        if ($apiKey !== '') {
            $saveOk = is_dir($dataDir) || @mkdir($dataDir, 0700, true);
            if ($saveOk) {
                // Restrict permissions before writing the secret, including on first save.
                $keyHandle = @fopen($keyFile, 'c');
                $saveOk = $keyHandle !== false && @chmod($keyFile, 0600);
                if ($keyHandle !== false) {
                    fclose($keyHandle);
                }
                if ($saveOk) {
                    $saveOk = @file_put_contents($keyFile, $apiKey, LOCK_EX) === strlen($apiKey);
                }
            }
        }
        $enabledValue = isset($_POST['Enabled']) ? '1' : '0';
        // Verify persisted values; older FPP releases do not return a save result.
        WriteSettingToFile('SiteUrl', $siteUrl, $repo);
        WriteSettingToFile('Enabled', $saveOk ? $enabledValue : '0', $repo);
        WriteSettingToFile('BackgroundPlaylist', $backgroundPlaylist, $repo);
        WriteSettingToFile('RequestPlaylist', $requestPlaylist, $repo);
        WriteSettingToFile('ShowPlaylist', $showPlaylist, $repo);
        $saveOk = $saveOk && ReadSettingFromFile('SiteUrl', $repo) === $siteUrl
            && ReadSettingFromFile('Enabled', $repo) === $enabledValue
            && ReadSettingFromFile('BackgroundPlaylist', $repo) === $backgroundPlaylist
            && ReadSettingFromFile('RequestPlaylist', $repo) === $requestPlaylist
            && ReadSettingFromFile('ShowPlaylist', $repo) === $showPlaylist;
        if ($saveOk) {
            $notice = 'Saved. The helper picks up changes within a few seconds.';
            $startHelper = true;
        } else {
            $notice = 'Could not save settings or the FPP key. Check plugin data/config permissions and run the plugin update/install again.';
            $noticeClass = 'alert-danger';
        }
    }
}

if ($startHelper) {
    $output = array();
    $exitCode = 1;
    $command = 'env FPPDIR=' . escapeshellarg($settings['fppDir'] ?? '/opt/fpp')
        . ' MEDIADIR=' . escapeshellarg($settings['mediaDirectory'])
        . ' /bin/bash ' . escapeshellarg(__DIR__ . '/scripts/postStart.sh') . ' 2>&1';
    exec($command, $output, $exitCode);
    if ($exitCode !== 0) {
        $notice .= ' The helper could not start. Check the recent log below. '
            . implode("\n", $output);
        $noticeClass = 'alert-danger';
    }
}

$enabled = ReadSettingFromFile('Enabled', $repo) === '1';
$siteUrl = ReadSettingFromFile('SiteUrl', $repo) ?: 'https://3117lights.com';
$keySaved = trim((string) @file_get_contents($keyFile)) !== '';
$backgroundPlaylist = ReadSettingFromFile('BackgroundPlaylist', $repo) ?: 'Post-Show';
$requestPlaylist = ReadSettingFromFile('RequestPlaylist', $repo) ?: 'Jukebox';
$showPlaylist = ReadSettingFromFile('ShowPlaylist', $repo) ?: 'Show';
$playlistNames = listPlaylistNames($settings);

$pid = @trim((string) @file_get_contents("$dataDir/daemon.pid"));
$running = ctype_digit($pid) && (int) $pid > 1
    && strpos((string) @file_get_contents("/proc/$pid/cmdline"), '3117lights.py') !== false;
clearstatcache(true, $logFile);
$logTail = file_exists($logFile) ? shell_exec('tail -n 20 ' . escapeshellarg($logFile)) : '';
$refreshUrl = '?plugin=' . rawurlencode(basename(__DIR__)) . '&page=content.php';
?>
<div class="container-fluid">
    <h2>3117 Lights <small class="text-body-secondary">v<?= htmlspecialchars((string) $pluginVersion) ?></small></h2>
    <p>Reports what is playing to the website and starts songs that visitors request. Nothing is sent until you enable it below.</p>

    <?php if ($notice !== '') { ?>
        <div class="alert <?= $noticeClass ?>"><?= htmlspecialchars($notice) ?></div>
    <?php } ?>

    <p>Helper:
        <strong class="<?= $running ? 'text-success' : 'text-danger' ?>"><?= $running ? 'running' : 'not running' ?></strong>
        <?php if (!$running) { ?><span class="text-body-secondary">(use Start helper below; startup failures appear in the log)</span><?php } ?>
    </p>

    <form method="post" class="mb-3">
        <button type="submit" name="action" value="start" class="btn btn-secondary" <?= $running ? 'disabled' : '' ?>>Start helper</button>
        <a class="btn btn-outline-secondary" href="<?= htmlspecialchars($refreshUrl) ?>">Refresh status and log</a>
    </form>
    <p class="text-body-secondary">Running means the helper is alive, not necessarily connected. The log shows disabled/missing-key states, connection errors, and playback accepted by the website.</p>

    <form method="post" class="mb-4 col-12 col-lg-6">
        <div class="form-check form-switch mb-3">
            <input class="form-check-input" type="checkbox" id="Enabled" name="Enabled" value="1" <?= $enabled ? 'checked' : '' ?>>
            <label class="form-check-label" for="Enabled">Enable connection to the website</label>
        </div>
        <div class="mb-3">
            <label class="form-label" for="SiteUrl">Site address</label>
            <input class="form-control" type="text" id="SiteUrl" name="SiteUrl" value="<?= htmlspecialchars($siteUrl) ?>">
        </div>
        <div class="mb-3">
            <label class="form-label" for="ApiKey">FPP key <?= $keySaved ? '(saved; leave blank to keep)' : '(required)' ?></label>
            <input class="form-control" type="password" id="ApiKey" name="ApiKey" autocomplete="off">
            <div class="form-text">The same value as FPP_API_KEY on the website.</div>
        </div>
        <div class="mb-3">
            <label class="form-label" for="ShowPlaylist">Show playlist</label>
            <select class="form-select" id="ShowPlaylist" name="ShowPlaylist">
                <?php if ($showPlaylist !== '' && !in_array($showPlaylist, $playlistNames, true)) { ?>
                    <option value="<?= htmlspecialchars($showPlaylist) ?>" selected>
                        <?= htmlspecialchars($showPlaylist) ?> (not found)
                    </option>
                <?php } ?>
                <?php foreach ($playlistNames as $name) { ?>
                    <option value="<?= htmlspecialchars($name) ?>" <?= $name === $showPlaylist ? 'selected' : '' ?>>
                        <?= htmlspecialchars($name) ?>
                    </option>
                <?php } ?>
            </select>
            <div class="form-text">The main show's songs; sent to the website so it can list them.</div>
        </div>
        <div class="mb-3">
            <label class="form-label" for="BackgroundPlaylist">Background (interruptible) playlist</label>
            <select class="form-select" id="BackgroundPlaylist" name="BackgroundPlaylist">
                <?php if ($backgroundPlaylist !== '' && !in_array($backgroundPlaylist, $playlistNames, true)) { ?>
                    <option value="<?= htmlspecialchars($backgroundPlaylist) ?>" selected>
                        <?= htmlspecialchars($backgroundPlaylist) ?> (not found)
                    </option>
                <?php } ?>
                <?php foreach ($playlistNames as $name) { ?>
                    <option value="<?= htmlspecialchars($name) ?>" <?= $name === $backgroundPlaylist ? 'selected' : '' ?>>
                        <?= htmlspecialchars($name) ?>
                    </option>
                <?php } ?>
            </select>
            <div class="form-text">Songs currently playing from this playlist can be interrupted by a visitor request.</div>
        </div>
        <div class="mb-3">
            <label class="form-label" for="RequestPlaylist">Visitor request playlist</label>
            <select class="form-select" id="RequestPlaylist" name="RequestPlaylist">
                <?php if ($requestPlaylist !== '' && !in_array($requestPlaylist, $playlistNames, true)) { ?>
                    <option value="<?= htmlspecialchars($requestPlaylist) ?>" selected>
                        <?= htmlspecialchars($requestPlaylist) ?> (not found)
                    </option>
                <?php } ?>
                <?php foreach ($playlistNames as $name) { ?>
                    <option value="<?= htmlspecialchars($name) ?>" <?= $name === $requestPlaylist ? 'selected' : '' ?>>
                        <?= htmlspecialchars($name) ?>
                    </option>
                <?php } ?>
            </select>
            <div class="form-text">Songs visitors may request; the website receives the exact names of its songs.</div>
        </div>
        <button type="submit" class="btn btn-primary">Save</button>
    </form>

    <h3>Recent log</h3>
    <pre class="border rounded p-2 bg-body-tertiary overflow-auto"><?= htmlspecialchars($logTail ?: 'No log entries yet.') ?></pre>
</div>
