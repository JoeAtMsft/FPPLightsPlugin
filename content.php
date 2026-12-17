<?php
$repo = 'fpp-plugin-3117lights';
$dataDir = $settings['mediaDirectory'] . "/plugindata/$repo";
$logFile = $settings['logDirectory'] . "/plugin-$repo.log";
$keyFile = "$dataDir/apikey";
$insertCommands = array('Insert Playlist After Current', 'Insert Playlist Immediate');
$notice = '';
$noticeClass = 'alert-success';

if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $siteUrl = rtrim(trim($_POST['SiteUrl'] ?? ''), '/');
    $insert = $_POST['InsertCommand'] ?? '';
    $apiKey = trim($_POST['ApiKey'] ?? '');

    if (!preg_match('#^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?$#', $siteUrl)) {
        $notice = 'Site address must look like https://3117lights.com';
        $noticeClass = 'alert-danger';
    } elseif (!in_array($insert, $insertCommands, true)) {
        $notice = 'Unknown request command.';
        $noticeClass = 'alert-danger';
    } else {
        WriteSettingToFile('Enabled', isset($_POST['Enabled']) ? '1' : '0', $repo);
        WriteSettingToFile('SiteUrl', $siteUrl, $repo);
        WriteSettingToFile('InsertCommand', $insert, $repo);
        if ($apiKey !== '') {
            if (!is_dir($dataDir)) {
                mkdir($dataDir, 0700, true);
            }
            file_put_contents($keyFile, $apiKey);
            chmod($keyFile, 0600);
        }
        $notice = 'Saved. The helper picks up changes within a few seconds.';
    }
}

$enabled = ReadSettingFromFile('Enabled', $repo) === '1';
$siteUrl = ReadSettingFromFile('SiteUrl', $repo) ?: 'https://3117lights.com';
$insert = ReadSettingFromFile('InsertCommand', $repo) ?: $insertCommands[0];
$keySaved = file_exists($keyFile);

$pid = @trim((string) @file_get_contents("$dataDir/daemon.pid"));
$running = ctype_digit($pid) && file_exists("/proc/$pid");
$logTail = file_exists($logFile) ? shell_exec('tail -n 20 ' . escapeshellarg($logFile)) : '';
?>
<div class="container-fluid">
    <h2>3117 Lights</h2>
    <p>Reports what is playing to the website and starts songs that visitors request. Nothing is sent until you enable it below.</p>

    <?php if ($notice !== '') { ?>
        <div class="alert <?= $noticeClass ?>"><?= htmlspecialchars($notice) ?></div>
    <?php } ?>

    <p>Helper:
        <strong class="<?= $running ? 'text-success' : 'text-danger' ?>"><?= $running ? 'running' : 'not running' ?></strong>
        <?php if (!$running) { ?><span class="text-body-secondary">(it starts with FPPD; restart FPPD if you just installed)</span><?php } ?>
    </p>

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
            <label class="form-label" for="InsertCommand">How requested songs start while something is playing</label>
            <select class="form-select" id="InsertCommand" name="InsertCommand">
                <?php foreach ($insertCommands as $c) { ?>
                    <option value="<?= htmlspecialchars($c) ?>" <?= $c === $insert ? 'selected' : '' ?>><?= htmlspecialchars($c) ?></option>
                <?php } ?>
            </select>
        </div>
        <button type="submit" class="btn btn-primary">Save</button>
    </form>

    <h3>Recent log</h3>
    <pre class="border rounded p-2 bg-body-tertiary overflow-auto"><?= htmlspecialchars($logTail ?: 'No log entries yet.') ?></pre>
</div>
