<?php
$cfgFile = "/home/fpp/media/config/fpp-mailbox.json";
$tokFile = "/home/fpp/media/config/fpp-mailbox.token";
$stFile = "/home/fpp/media/config/fpp-mailbox-status.json";
$stateFile = "/home/fpp/media/config/fpp-mailbox-state.json";
$msg = "";
$cfg = file_exists($cfgFile) ? json_decode(file_get_contents($cfgFile), true) : array();
if (!is_array($cfg)) $cfg = array();
$cfg += array("repo" => "", "branch" => "main", "poll_sec" => 20, "allowed_plugins" => array("fpp-house-scores"));

if ($_SERVER['REQUEST_METHOD'] === 'POST' && isset($_POST['save'])) {
    $repo = trim($_POST['repo'] ?? "");
    if ($repo !== "" && !preg_match('/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/', $repo)) {
        $msg = "Not saved: the repo must look like owner/name.";
    } else {
        $cfg['repo'] = $repo;
        $cfg['branch'] = preg_replace('/[^A-Za-z0-9_.\/-]/', '', trim($_POST['branch'] ?? "main")) ?: "main";
        $cfg['poll_sec'] = max(10, min(300, intval($_POST['poll_sec'] ?? 20)));
        $pl = array_values(array_filter(array_map('trim', explode(",", $_POST['allowed_plugins'] ?? ""))));
        $cfg['allowed_plugins'] = array_values(array_diff($pl, array("fpp-mailbox")));  // never updates itself
        $cfg['allowed_services'] = $cfg['allowed_plugins'];
        file_put_contents($cfgFile, json_encode($cfg, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES));
        $tok = trim($_POST['token'] ?? "");
        if ($tok !== "") {
            $old = umask(0077);
            file_put_contents($tokFile, $tok);
            umask($old);
            @chmod($tokFile, 0600);
        }
        if (!empty($_POST['clear_token'])) { @unlink($tokFile); }
        exec("sudo -n /bin/bash " . escapeshellarg(dirname(__FILE__) . "/scripts/postStart.sh") . " > /dev/null 2>&1");
        $msg = "Saved. The mailbox restarted and will check the repo within a minute.";
    }
}
$tokSet = file_exists($tokFile) && filesize($tokFile) > 0;
$tokHint = "";
if ($tokSet) { $t = @file_get_contents($tokFile); if ($t !== false) $tokHint = "ends in ..." . substr(trim($t), -4); }
$st = file_exists($stFile) ? json_decode(file_get_contents($stFile), true) : null;
$state = file_exists($stateFile) ? json_decode(file_get_contents($stateFile), true) : null;
?>
<?php if ($_SERVER['REQUEST_METHOD'] === 'POST') { ?>
<script>if (window.history.replaceState) { window.history.replaceState(null, null, window.location.href); }</script>
<?php } ?>
<div class="container-fluid">
<h2>Mailbox</h2>
<p>Lets Claude run allow-listed actions on this FPP (status, logs, playlists, file uploads, plugin updates to
tagged releases) through a private GitHub repo. There is no shell access.</p>
<?php if ($msg) echo "<p><b>" . htmlspecialchars($msg) . "</b></p>"; ?>
<h4>Status</h4>
<?php if (!$st) { echo "<p>No status yet - the service writes one after its first check.</p>"; } else { ?>
<table class="fppTable">
<tr><td>Version</td><td><?php echo htmlspecialchars($st['version']); ?> (started <?php echo htmlspecialchars($st['started']); ?>)</td></tr>
<tr><td>Repo</td><td><?php echo htmlspecialchars($st['repo'] ?: "-"); ?></td></tr>
<tr><td>Last check</td><td><?php echo htmlspecialchars(($st['last_poll'] ?: "never") . " (" . $st['polls'] . " checks)"); ?></td></tr>
<tr><td>Last command</td><td><?php echo htmlspecialchars($st['last_command'] ?: "-"); ?></td></tr>
<tr><td>Problem</td><td><?php echo $st['last_error'] ? "<b>" . htmlspecialchars($st['last_error']) . "</b>" : "none"; ?></td></tr>
</table>
<?php } ?>
<?php if (!empty($state['recent'])) { ?>
<h4>Recent commands</h4>
<ul><?php foreach (array_reverse($state['recent']) as $r) echo "<li>" . htmlspecialchars($r['at'] . " - " . $r['id'] . " - " . ($r['ok'] ? "ok" : "ERROR")) . "</li>"; ?></ul>
<?php } ?>
<h4>Settings</h4>
<form method="post">
<input type="hidden" name="save" value="1">
<table class="fppTable">
<tr><td>Ops repo (private)</td><td><input name="repo" size="40" placeholder="DeYoTechnologies/fpp-ops" value="<?php echo htmlspecialchars($cfg['repo']); ?>"></td></tr>
<tr><td>Branch</td><td><input name="branch" size="12" value="<?php echo htmlspecialchars($cfg['branch']); ?>"></td></tr>
<tr><td>GitHub token</td><td><input name="token" type="password" size="40" autocomplete="off" placeholder="<?php echo $tokSet ? "saved (" . htmlspecialchars($tokHint) . ") - leave empty to keep" : "paste fine-grained token"; ?>">
 <?php if ($tokSet) { ?><label><input type="checkbox" name="clear_token" value="1"> remove saved token</label><?php } ?></td></tr>
<tr><td>Check every (seconds)</td><td><input name="poll_sec" size="5" value="<?php echo intval($cfg['poll_sec']); ?>"></td></tr>
<tr><td>Plugins it may update</td><td><input name="allowed_plugins" size="40" value="<?php echo htmlspecialchars(implode(", ", $cfg['allowed_plugins'])); ?>"> (comma separated)</td></tr>
</table>
<p><input type="submit" class="buttons" value="Save and restart"></p>
</form>
<p>Token: GitHub &rarr; Settings &rarr; Developer settings &rarr; Fine-grained tokens. Repository access: only the ops
repo. Permissions: Contents = Read and write. The token is stored in <?php echo htmlspecialchars($tokFile); ?>
(readable only by FPP) and is never shown again.</p>
<h4>Recent log</h4>
<pre style="max-height:260px;overflow:auto;font-size:11px"><?php
$lf = "/home/fpp/media/logs/fpp-mailbox.log";
if (file_exists($lf)) { $lines = file($lf); echo htmlspecialchars(implode("", array_slice($lines, -30))); }
?></pre>
</div>
