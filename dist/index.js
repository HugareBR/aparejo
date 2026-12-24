const manifest = {"name":"Aparejo"};
const API_VERSION = 2;
const internalAPIConnection = window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit;
if (!internalAPIConnection) {
    throw new Error('[@decky/api]: Failed to connect to the loader as as the loader API was not initialized.');
}
let api;
try {
    api = internalAPIConnection.connect(API_VERSION, manifest.name);
}
catch {
    api = internalAPIConnection.connect(1, manifest.name);
}
const call = api.call;
const toaster = api.toaster;

const { useState, useEffect, useRef } = SP_REACT;
const h = SP_JSX.jsx;
const hs = SP_JSX.jsxs;

const mhz = (hz) => Math.round(hz / 1000000);
const khzToMhz = (khz) => Math.round(khz / 1000);

// ---- languages: Steam's own language picks the text (English when it has none of these) ----
const STRINGS = {
    en: {
        mode_off: "Fixed", lim_gamescope: "Steam", lim_off: "No lock",
        modetxt_off: "Fixed clocks: the limits below apply.",
        modetxt_gpu: "The GPU looks for the lowest clock that keeps up with the game. The CPU stays at the limits below.",
        modetxt_cpu: "The CPU looks for the lowest clock that holds the target. The GPU stays at the limits below.",
        modetxt_both: "CPU and GPU look for the lowest clocks that hold the target. Saves the most.",
        st_base: "measuring", st_gpu: "tuning the GPU", st_down: "looking for the lowest clock", st_hold: "stable", st_recover: "recovering", st_limit: "at this device's limit",
        limtxt_gamescope: "Steam's frame limiter (gamescope). Applies at once and goes back to normal when the game closes. It only holds rates that divide the screen's Hz evenly (60 Hz: 60, 30, 20, 15); for others use MangoHud.",
        limtxt_mangohud: "Invisible MangoHud inside the game. Turns on and off at once (only the first launch after the profile is made needs a restart of the game).",
        limtxt_off: "Nothing is limited from here: the game runs free, or at the limit set in its own options.",
        core_small: "Small cores", core_mid: "Mid cores", core_big: "Big cores", cluster: "Cluster {0}", game_n: "Game {0}",
        loading: "Loading…", nogame_title: "No game running",
        nogame_text: "Open a game and come back here. Settings are saved per game and come back on their own when it starts; outside them Armada's power profile applies.",
        own_label: "Own settings", own_on: "Saved for this game; they come back on their own when it starts.", own_off: "Off: Armada's power profile applies.", own_new: "New game: nothing is changed until you pick something here.",
        auto_label: "Automatic", fps_label: "FPS target: {0}", fps_none: "FPS: no target",
        fps_desc_on: "Clocks go down to the lowest that holds this target.", fps_desc_off: "No target: nothing is locked, and the automatic GPU only follows how busy it is.",
        lock_label: "Lock FPS with",
        mh_method_label: "MangoHud lock type", mhm_early: "Early: waits before showing each frame. The most even frame pacing (smoothest picture), with a little more input delay. Recommended.", mhm_late: "Late: waits after showing each frame. The lowest input delay, but frame times can be a little less even (MangoHud's own default).",
        status_fps: "{0} FPS  ·  target {1}  ·  {2}", status_cpu: "CPU {0} MHz", status_gpu: "GPU {0} MHz  ·  {1}% busy", applying: "Applying…",
        note_fpserr: "FPS target has no effect: {0}",
        note_mh_pending: "MangoHud isn't loaded in this game yet: restart the game once. Until then Steam's limiter holds the FPS.",
        note_lim_fail: "The FPS went over the target: the chosen lock isn't holding this game.",
        note_vela: "Game with Vela: without an FPS target the automatic GPU may stutter a little. With a target, every step down is checked.",
        ceil_suffix: " · ceiling", gpu_ceil: "GPU · ceiling", gpu_max: "GPU maximum", gpu_floor: "GPU · floor", gpu_min: "GPU minimum",
        note_userspace: "Steam's manual GPU clock is on; the GPU limits here only apply with it off.",
        learned: "Learned: CPU {0} MHz. The next session starts from there.", forget: "Restart learning",
        usually: "Usually enough: CPU {0} MHz. The clocks are worked out again all the time.",
        limits_auto: "Automatic limits", limits: "Limits", error: "Error: {0}", mh_read_err: "could not read the game's launch options",
        fps_desc_fixed: "The lock below holds the game at this rate, also with fixed clocks.",
        st_idle: "waiting (loading or menu)",
        cores_title: "CPU cores",
        cores_help: "Press a core to turn it off or on for this game.",
        cores_all: "All cores", cores_only_big: "Big cores only", cores_only_small: "Small cores only", cores_few: "Big + 2 small",
        cores_auto: "Turn cores off automatically",
        cores_checking: "Checking…", cores_done: "Done",
        status_use: "The game uses {0} of {1} cores",
        up_button: "Update to {0}",
        up_busy: "Downloading and checking…",
        up_confirm: "Confirm in Decky's window, on Steam's main screen (behind the game).",
        up_new: "Aparejo {0} is available",
        up_check: "Check for updates",
        up_latest: "Up to date.",
        up_auto: "Check for updates by itself",
        up_err: "Could not check for updates. Is the Wi-Fi on?",
        up_err_sum: "The download did not pass the check; nothing was installed.",
    },
    pt: {
        mode_off: "Fixo", lim_gamescope: "Steam", lim_off: "Sem trava",
        modetxt_off: "Clocks fixos: valem os limites abaixo.",
        modetxt_gpu: "A GPU busca o menor clock que dá conta do jogo. A CPU fica nos limites abaixo.",
        modetxt_cpu: "A CPU busca o menor clock que segura a meta. A GPU fica nos limites abaixo.",
        modetxt_both: "CPU e GPU buscam o menor clock que segura a meta. É o que mais economiza.",
        st_base: "medindo", st_gpu: "ajustando a GPU", st_down: "procurando o menor clock", st_hold: "estável", st_recover: "recuperando", st_limit: "no limite do aparelho",
        limtxt_gamescope: "Trava do Steam (gamescope). Vale na hora e volta ao normal quando o jogo fecha. Só segura valores que dividem os Hz da tela (60 Hz: 60, 30, 20, 15); para os outros, use o MangoHud.",
        limtxt_mangohud: "MangoHud invisível dentro do jogo. Liga e desliga na hora (só na primeira vez que o jogo tem perfil é preciso reabri-lo).",
        limtxt_off: "Nada é limitado por aqui: o jogo roda solto ou no limite das opções dele.",
        core_small: "Núcleos menores", core_mid: "Núcleos médios", core_big: "Núcleos maiores", cluster: "Cluster {0}", game_n: "Jogo {0}",
        loading: "Carregando…", nogame_title: "Nenhum jogo aberto",
        nogame_text: "Abra um jogo e volte aqui. Os ajustes ficam salvos para cada jogo e voltam sozinhos quando ele abrir; fora deles vale o perfil de energia do Armada.",
        own_label: "Ajustes próprios", own_on: "Salvos para este jogo; voltam sozinhos quando ele abrir.", own_off: "Desligado: vale o perfil de energia do Armada.", own_new: "Jogo novo: nada muda até você mexer em algo aqui.",
        auto_label: "Automático", fps_label: "Meta de FPS: {0}", fps_none: "FPS: sem meta",
        fps_desc_on: "Os clocks descem até o menor que segura essa meta.", fps_desc_off: "Sem meta: nada é travado, e a GPU automática segue só o quanto está ocupada.",
        lock_label: "Travar FPS pelo",
        mh_method_label: "Tipo de trava do MangoHud", mhm_early: "Early: espera antes de mostrar cada quadro. Ritmo de quadros mais regular (imagem mais lisa), com um pouco mais de atraso nos comandos. Recomendado.", mhm_late: "Late: espera depois de mostrar cada quadro. Menor atraso nos comandos, mas o ritmo dos quadros pode ficar um pouco menos regular (padrão do próprio MangoHud).",
        status_fps: "{0} FPS  ·  meta {1}  ·  {2}", status_cpu: "CPU {0} MHz", status_gpu: "GPU {0} MHz  ·  {1}% ocupada", applying: "Aplicando…",
        note_fpserr: "Meta de FPS sem efeito: {0}",
        note_mh_pending: "O MangoHud ainda não está carregado neste jogo: reabra o jogo uma vez. Até lá, a trava do Steam segura o FPS.",
        note_lim_fail: "O FPS passou da meta: a trava escolhida não está segurando este jogo.",
        note_vela: "Jogo com Vela: sem meta de FPS a GPU automática pode dar pequenos engasgos. Com meta, cada descida é conferida.",
        ceil_suffix: " · teto", gpu_ceil: "GPU · teto", gpu_max: "GPU máxima", gpu_floor: "GPU · piso", gpu_min: "GPU mínima",
        note_userspace: "O clock manual da GPU do Steam está ligado; os limites de GPU daqui só valem com ele desligado.",
        learned: "Aprendido: CPU {0} MHz. A próxima partida começa daí.", forget: "Recomeçar o aprendizado",
        usually: "Costuma bastar: CPU {0} MHz. O clock é recalculado o tempo todo.",
        limits_auto: "Limites do automático", limits: "Limites", error: "Erro: {0}", mh_read_err: "não consegui ler as opções de inicialização do jogo",
        fps_desc_fixed: "A trava abaixo segura o jogo nesse valor, mesmo com clocks fixos.",
        st_idle: "aguardando (carregando ou menu)",
        cores_title: "Núcleos da CPU",
        cores_help: "Aperte um núcleo para desligar ou ligar neste jogo.",
        cores_all: "Todos", cores_only_big: "Só os maiores", cores_only_small: "Só os menores", cores_few: "Maiores + 2",
        cores_auto: "Desligar núcleos sozinho",
        cores_checking: "Checando…", cores_done: "Concluído",
        status_use: "O jogo usa {0} de {1} núcleos",
        up_button: "Atualizar para a {0}",
        up_busy: "Baixando e conferindo…",
        up_confirm: "Confirme na janela do Decky, na tela principal da Steam (atrás do jogo).",
        up_new: "Aparejo {0} disponível",
        up_check: "Procurar atualização",
        up_latest: "Você já tem a versão mais nova.",
        up_auto: "Procurar atualizações sozinho",
        up_err: "Não consegui procurar atualizações. O Wi-Fi está ligado?",
        up_err_sum: "O arquivo baixado não passou na conferência; nada foi instalado.",
    },
    es: {
        mode_off: "Fijo", lim_gamescope: "Steam", lim_off: "Sin límite",
        modetxt_off: "Relojes fijos: se aplican los límites de abajo.",
        modetxt_gpu: "La GPU busca el reloj más bajo que da abasto con el juego. La CPU queda en los límites de abajo.",
        modetxt_cpu: "La CPU busca el reloj más bajo que mantiene el objetivo. La GPU queda en los límites de abajo.",
        modetxt_both: "CPU y GPU buscan los relojes más bajos que mantienen el objetivo. Es lo que más ahorra.",
        st_base: "midiendo", st_gpu: "ajustando la GPU", st_down: "buscando el reloj más bajo", st_hold: "estable", st_recover: "recuperando", st_limit: "al límite del dispositivo",
        limtxt_gamescope: "Limitador de Steam (gamescope). Se aplica al instante y vuelve a la normalidad al cerrar el juego. Solo mantiene valores que dividen los Hz de la pantalla (60 Hz: 60, 30, 20, 15); para los demás, usa MangoHud.",
        limtxt_mangohud: "MangoHud invisible dentro del juego. Se activa y desactiva al instante (solo el primer inicio tras crear el perfil requiere reiniciar el juego).",
        limtxt_off: "Aquí no se limita nada: el juego va libre o con el límite de sus propias opciones.",
        core_small: "Núcleos pequeños", core_mid: "Núcleos medios", core_big: "Núcleos grandes", cluster: "Clúster {0}", game_n: "Juego {0}",
        loading: "Cargando…", nogame_title: "Ningún juego abierto",
        nogame_text: "Abre un juego y vuelve aquí. Los ajustes se guardan por juego y vuelven solos cuando se inicia; fuera de ellos se aplica el perfil de energía de Armada.",
        own_label: "Ajustes propios", own_on: "Guardados para este juego; vuelven solos cuando se inicia.", own_off: "Desactivado: se aplica el perfil de energía de Armada.", own_new: "Juego nuevo: nada cambia hasta que elijas algo aquí.",
        auto_label: "Automático", fps_label: "Objetivo de FPS: {0}", fps_none: "FPS: sin objetivo",
        fps_desc_on: "Los relojes bajan hasta el mínimo que mantiene este objetivo.", fps_desc_off: "Sin objetivo: no se limita nada y la GPU automática solo sigue cuán ocupada está.",
        lock_label: "Limitar FPS con",
        mh_method_label: "Tipo de límite de MangoHud", mhm_early: "Early: espera antes de mostrar cada fotograma. El ritmo de fotogramas más regular (imagen más fluida), con algo más de retraso de entrada. Recomendado.", mhm_late: "Late: espera después de mostrar cada fotograma. El menor retraso de entrada, pero el ritmo puede ser algo menos regular (predeterminado de MangoHud).",
        status_fps: "{0} FPS  ·  objetivo {1}  ·  {2}", status_cpu: "CPU {0} MHz", status_gpu: "GPU {0} MHz  ·  {1}% ocupada", applying: "Aplicando…",
        note_fpserr: "El objetivo de FPS no tiene efecto: {0}",
        note_mh_pending: "MangoHud aún no está cargado en este juego: reinicia el juego una vez. Mientras tanto, el limitador de Steam mantiene los FPS.",
        note_lim_fail: "Los FPS superaron el objetivo: el limitador elegido no está frenando este juego.",
        note_vela: "Juego con Vela: sin objetivo de FPS la GPU automática puede dar pequeños tirones. Con objetivo, cada bajada se comprueba.",
        ceil_suffix: " · techo", gpu_ceil: "GPU · techo", gpu_max: "GPU máxima", gpu_floor: "GPU · piso", gpu_min: "GPU mínima",
        note_userspace: "El reloj manual de GPU de Steam está activado; los límites de GPU de aquí solo valen con él desactivado.",
        learned: "Aprendido: CPU {0} MHz. La próxima sesión empieza desde ahí.", forget: "Reiniciar el aprendizaje",
        usually: "Suele bastar: CPU {0} MHz. La frecuencia se recalcula todo el tiempo.",
        limits_auto: "Límites del modo automático", limits: "Límites", error: "Error: {0}", mh_read_err: "no se pudieron leer las opciones de lanzamiento del juego",
        fps_desc_fixed: "El límite de abajo mantiene el juego a este ritmo, también con relojes fijos.",
        st_idle: "en espera (carga o menú)",
        cores_title: "Núcleos de la CPU",
        cores_help: "Pulsa un núcleo para apagarlo o encenderlo en este juego.",
        cores_all: "Todos", cores_only_big: "Solo los grandes", cores_only_small: "Solo los pequeños", cores_few: "Grandes + 2",
        cores_auto: "Apagar núcleos automáticamente",
        cores_checking: "Comprobando…", cores_done: "Completado",
        status_use: "El juego usa {0} de {1} núcleos",
        up_button: "Actualizar a {0}",
        up_busy: "Descargando y comprobando…",
        up_confirm: "Confirma en la ventana de Decky, en la pantalla principal de Steam (detrás del juego).",
        up_new: "Aparejo {0} disponible",
        up_check: "Buscar actualización",
        up_latest: "Ya tienes la última versión.",
        up_auto: "Buscar actualizaciones por sí solo",
        up_err: "No se pudo buscar actualizaciones. ¿Está activado el Wi-Fi?",
        up_err_sum: "La descarga no pasó la comprobación; no se instaló nada.",
    },
    fr: {
        mode_off: "Fixe", lim_gamescope: "Steam", lim_off: "Sans limite",
        modetxt_off: "Fréquences fixes : les limites ci-dessous s'appliquent.",
        modetxt_gpu: "Le GPU cherche la fréquence la plus basse qui suffit au jeu. Le CPU reste aux limites ci-dessous.",
        modetxt_cpu: "Le CPU cherche la fréquence la plus basse qui tient l'objectif. Le GPU reste aux limites ci-dessous.",
        modetxt_both: "CPU et GPU cherchent les fréquences les plus basses qui tiennent l'objectif. C'est le plus économe.",
        st_base: "mesure", st_gpu: "réglage du GPU", st_down: "recherche de la fréquence la plus basse", st_hold: "stable", st_recover: "récupération", st_limit: "à la limite de l'appareil",
        limtxt_gamescope: "Limiteur de Steam (gamescope). S'applique tout de suite et revient à la normale à la fermeture du jeu. Il ne tient que les valeurs qui divisent les Hz de l'écran (60 Hz : 60, 30, 20, 15) ; pour les autres, utilisez MangoHud.",
        limtxt_mangohud: "MangoHud invisible dans le jeu. S'active et se désactive tout de suite (seul le premier lancement après la création du profil demande de relancer le jeu).",
        limtxt_off: "Rien n'est limité ici : le jeu tourne librement ou à la limite de ses propres options.",
        core_small: "Petits cœurs", core_mid: "Cœurs moyens", core_big: "Grands cœurs", cluster: "Groupe {0}", game_n: "Jeu {0}",
        loading: "Chargement…", nogame_title: "Aucun jeu lancé",
        nogame_text: "Lancez un jeu et revenez ici. Les réglages sont enregistrés par jeu et reviennent d'eux-mêmes à son lancement ; ailleurs, le profil d'énergie d'Armada s'applique.",
        own_label: "Réglages propres", own_on: "Enregistrés pour ce jeu ; ils reviennent d'eux-mêmes à son lancement.", own_off: "Désactivé : le profil d'énergie d'Armada s'applique.", own_new: "Nouveau jeu : rien ne change tant que vous ne choisissez rien ici.",
        auto_label: "Automatique", fps_label: "Objectif FPS : {0}", fps_none: "FPS : aucun objectif",
        fps_desc_on: "Les fréquences descendent jusqu'à la plus basse qui tient cet objectif.", fps_desc_off: "Sans objectif : rien n'est limité et le GPU automatique suit seulement sa charge.",
        lock_label: "Limiter les FPS avec",
        mh_method_label: "Type de limite MangoHud", mhm_early: "Early : attend avant d'afficher chaque image. Rythme d'images le plus régulier (image plus fluide), avec un peu plus de latence. Recommandé.", mhm_late: "Late : attend après avoir affiché chaque image. Latence la plus faible, mais le rythme peut être un peu moins régulier (défaut de MangoHud).",
        status_fps: "{0} FPS  ·  objectif {1}  ·  {2}", status_cpu: "CPU {0} MHz", status_gpu: "GPU {0} MHz  ·  {1} % occupé", applying: "Application…",
        note_fpserr: "L'objectif FPS est sans effet : {0}",
        note_mh_pending: "MangoHud n'est pas encore chargé dans ce jeu : relancez le jeu une fois. D'ici là, le limiteur de Steam tient les FPS.",
        note_lim_fail: "Les FPS ont dépassé l'objectif : le limiteur choisi ne retient pas ce jeu.",
        note_vela: "Jeu avec Vela : sans objectif FPS, le GPU automatique peut avoir de petites saccades. Avec un objectif, chaque baisse est vérifiée.",
        ceil_suffix: " · plafond", gpu_ceil: "GPU · plafond", gpu_max: "GPU maximum", gpu_floor: "GPU · plancher", gpu_min: "GPU minimum",
        note_userspace: "La fréquence GPU manuelle de Steam est activée ; les limites GPU d'ici ne s'appliquent que si elle est désactivée.",
        learned: "Appris : CPU {0} MHz. La prochaine session part de là.", forget: "Recommencer l'apprentissage",
        usually: "Suffit d'habitude : CPU {0} MHz. La fréquence est recalculée en permanence.",
        limits_auto: "Limites du mode automatique", limits: "Limites", error: "Erreur : {0}", mh_read_err: "impossible de lire les options de lancement du jeu",
        fps_desc_fixed: "La limite ci-dessous tient le jeu à cette cadence, même à fréquences fixes.",
        st_idle: "en attente (chargement ou menu)",
        cores_title: "Cœurs du CPU",
        cores_help: "Appuyez sur un cœur pour l'éteindre ou l'allumer dans ce jeu.",
        cores_all: "Tous", cores_only_big: "Gros cœurs seuls", cores_only_small: "Petits cœurs seuls", cores_few: "Gros + 2 petits",
        cores_auto: "Éteindre des cœurs automatiquement",
        cores_checking: "Vérification…", cores_done: "Terminé",
        status_use: "Le jeu utilise {0} cœurs sur {1}",
        up_button: "Mettre à jour vers {0}",
        up_busy: "Téléchargement et vérification…",
        up_confirm: "Confirmez dans la fenêtre de Decky, sur l'écran principal de Steam (derrière le jeu).",
        up_new: "Aparejo {0} est disponible",
        up_check: "Rechercher une mise à jour",
        up_latest: "Vous avez la dernière version.",
        up_auto: "Rechercher les mises à jour tout seul",
        up_err: "Impossible de rechercher les mises à jour. Le Wi-Fi est-il activé ?",
        up_err_sum: "Le fichier n'a pas passé la vérification ; rien n'a été installé.",
    },
    de: {
        mode_off: "Fest", lim_gamescope: "Steam", lim_off: "Ohne",
        modetxt_off: "Feste Takte: Es gelten die Grenzen unten.",
        modetxt_gpu: "Die GPU sucht den niedrigsten Takt, der für das Spiel reicht. Die CPU bleibt bei den Grenzen unten.",
        modetxt_cpu: "Die CPU sucht den niedrigsten Takt, der das Ziel hält. Die GPU bleibt bei den Grenzen unten.",
        modetxt_both: "CPU und GPU suchen die niedrigsten Takte, die das Ziel halten. Spart am meisten.",
        st_base: "misst", st_gpu: "stellt die GPU ein", st_down: "sucht den niedrigsten Takt", st_hold: "stabil", st_recover: "erholt sich", st_limit: "am Limit des Geräts",
        limtxt_gamescope: "Steams Bildratenbegrenzer (gamescope). Wirkt sofort und wird beim Beenden des Spiels zurückgesetzt. Hält nur Werte, durch die sich die Hz des Bildschirms teilen lassen (60 Hz: 60, 30, 20, 15); für andere MangoHud nehmen.",
        limtxt_mangohud: "Unsichtbares MangoHud im Spiel. Schaltet sofort ein und aus (nur der erste Start nach dem Anlegen des Profils braucht einen Neustart des Spiels).",
        limtxt_off: "Hier wird nichts begrenzt: Das Spiel läuft frei oder mit der Grenze aus seinen eigenen Optionen.",
        core_small: "Kleine Kerne", core_mid: "Mittlere Kerne", core_big: "Große Kerne", cluster: "Cluster {0}", game_n: "Spiel {0}",
        loading: "Lädt…", nogame_title: "Kein Spiel geöffnet",
        nogame_text: "Starte ein Spiel und komm hierher zurück. Einstellungen werden pro Spiel gespeichert und beim Start automatisch übernommen; sonst gilt Armadas Energieprofil.",
        own_label: "Eigene Einstellungen", own_on: "Für dieses Spiel gespeichert; werden beim Start automatisch übernommen.", own_off: "Aus: Armadas Energieprofil gilt.", own_new: "Neues Spiel: Es ändert sich nichts, bis du hier etwas auswählst.",
        auto_label: "Automatik", fps_label: "FPS-Ziel: {0}", fps_none: "FPS: kein Ziel",
        fps_desc_on: "Die Takte sinken bis zum niedrigsten, der dieses Ziel hält.", fps_desc_off: "Ohne Ziel wird nichts begrenzt, und die automatische GPU folgt nur ihrer Auslastung.",
        lock_label: "FPS begrenzen mit",
        mh_method_label: "MangoHud-Begrenzungsart", mhm_early: "Early: wartet vor dem Anzeigen jedes Bildes. Gleichmäßigste Bildzeiten (flüssigstes Bild), etwas mehr Eingabeverzögerung. Empfohlen.", mhm_late: "Late: wartet nach dem Anzeigen jedes Bildes. Geringste Eingabeverzögerung, Bildzeiten etwas weniger gleichmäßig (MangoHud-Standard).",
        status_fps: "{0} FPS  ·  Ziel {1}  ·  {2}", status_cpu: "CPU {0} MHz", status_gpu: "GPU {0} MHz  ·  {1} % ausgelastet", applying: "Wird angewendet…",
        note_fpserr: "FPS-Ziel ohne Wirkung: {0}",
        note_mh_pending: "MangoHud ist in diesem Spiel noch nicht geladen: Spiel einmal neu starten. Bis dahin hält Steams Begrenzer die FPS.",
        note_lim_fail: "Die FPS liegen über dem Ziel: Der gewählte Begrenzer hält dieses Spiel nicht.",
        note_vela: "Spiel mit Vela: Ohne FPS-Ziel kann die automatische GPU leicht ruckeln. Mit Ziel wird jeder Schritt nach unten geprüft.",
        ceil_suffix: " · Obergrenze", gpu_ceil: "GPU · Obergrenze", gpu_max: "GPU maximal", gpu_floor: "GPU · Untergrenze", gpu_min: "GPU minimal",
        note_userspace: "Steams manueller GPU-Takt ist an; die GPU-Grenzen hier gelten nur, wenn er aus ist.",
        learned: "Gelernt: CPU {0} MHz. Die nächste Sitzung beginnt dort.", forget: "Lernen neu starten",
        usually: "Reicht meistens: CPU {0} MHz. Der Takt wird ständig neu berechnet.",
        limits_auto: "Grenzen der Automatik", limits: "Grenzen", error: "Fehler: {0}", mh_read_err: "Startoptionen des Spiels konnten nicht gelesen werden",
        fps_desc_fixed: "Die Begrenzung unten hält das Spiel bei diesem Wert, auch mit festen Takten.",
        st_idle: "wartet (Laden oder Menü)",
        cores_title: "CPU-Kerne",
        cores_help: "Drücke auf einen Kern, um ihn für dieses Spiel aus- oder einzuschalten.",
        cores_all: "Alle", cores_only_big: "Nur große", cores_only_small: "Nur kleine", cores_few: "Große + 2 kleine",
        cores_auto: "Kerne automatisch abschalten",
        cores_checking: "Wird geprüft…", cores_done: "Fertig",
        status_use: "Das Spiel nutzt {0} von {1} Kernen",
        up_button: "Auf {0} aktualisieren",
        up_busy: "Wird geladen und geprüft…",
        up_confirm: "Bitte im Decky-Fenster bestätigen, auf dem Steam-Hauptbildschirm (hinter dem Spiel).",
        up_new: "Aparejo {0} ist verfügbar",
        up_check: "Nach Updates suchen",
        up_latest: "Du hast die neueste Version.",
        up_auto: "Selbst nach Updates suchen",
        up_err: "Updates konnten nicht gesucht werden. Ist das WLAN an?",
        up_err_sum: "Der Download hat die Prüfung nicht bestanden; nichts wurde installiert.",
    },
    it: {
        mode_off: "Fisso", lim_gamescope: "Steam", lim_off: "Nessuno",
        modetxt_off: "Frequenze fisse: valgono i limiti qui sotto.",
        modetxt_gpu: "La GPU cerca la frequenza più bassa che basta al gioco. La CPU resta ai limiti qui sotto.",
        modetxt_cpu: "La CPU cerca la frequenza più bassa che mantiene l'obiettivo. La GPU resta ai limiti qui sotto.",
        modetxt_both: "CPU e GPU cercano le frequenze più basse che mantengono l'obiettivo. È ciò che fa risparmiare di più.",
        st_base: "misurazione", st_gpu: "regolazione della GPU", st_down: "ricerca della frequenza più bassa", st_hold: "stabile", st_recover: "recupero", st_limit: "al limite del dispositivo",
        limtxt_gamescope: "Limitatore di Steam (gamescope). Si applica subito e torna normale alla chiusura del gioco. Tiene solo i valori che dividono gli Hz dello schermo (60 Hz: 60, 30, 20, 15); per gli altri usa MangoHud.",
        limtxt_mangohud: "MangoHud invisibile nel gioco. Si attiva e disattiva subito (solo il primo avvio dopo la creazione del profilo richiede di riavviare il gioco).",
        limtxt_off: "Qui non si limita nulla: il gioco gira libero o al limite delle sue opzioni.",
        core_small: "Core piccoli", core_mid: "Core medi", core_big: "Core grandi", cluster: "Cluster {0}", game_n: "Gioco {0}",
        loading: "Caricamento…", nogame_title: "Nessun gioco aperto",
        nogame_text: "Apri un gioco e torna qui. Le impostazioni sono salvate per ogni gioco e tornano da sole quando si avvia; altrimenti vale il profilo energetico di Armada.",
        own_label: "Impostazioni proprie", own_on: "Salvate per questo gioco; tornano da sole quando si avvia.", own_off: "Disattivato: vale il profilo energetico di Armada.", own_new: "Gioco nuovo: non cambia nulla finché non scegli qualcosa qui.",
        auto_label: "Automatico", fps_label: "Obiettivo FPS: {0}", fps_none: "FPS: nessun obiettivo",
        fps_desc_on: "Le frequenze scendono fino alla più bassa che mantiene questo obiettivo.", fps_desc_off: "Senza obiettivo: nulla è limitato e la GPU automatica segue solo il proprio carico.",
        lock_label: "Limita FPS con",
        mh_method_label: "Tipo di limite MangoHud", mhm_early: "Early: attende prima di mostrare ogni fotogramma. Ritmo dei fotogrammi più regolare (immagine più fluida), con un po' più di ritardo dei comandi. Consigliato.", mhm_late: "Late: attende dopo aver mostrato ogni fotogramma. Ritardo dei comandi minimo, ma il ritmo può essere un po' meno regolare (predefinito di MangoHud).",
        status_fps: "{0} FPS  ·  obiettivo {1}  ·  {2}", status_cpu: "CPU {0} MHz", status_gpu: "GPU {0} MHz  ·  {1}% occupata", applying: "Applicazione…",
        note_fpserr: "L'obiettivo FPS non ha effetto: {0}",
        note_mh_pending: "MangoHud non è ancora caricato in questo gioco: riavvia il gioco una volta. Fino ad allora il limitatore di Steam tiene gli FPS.",
        note_lim_fail: "Gli FPS hanno superato l'obiettivo: il limitatore scelto non trattiene questo gioco.",
        note_vela: "Gioco con Vela: senza obiettivo FPS la GPU automatica può avere piccoli scatti. Con un obiettivo, ogni discesa viene verificata.",
        ceil_suffix: " · tetto", gpu_ceil: "GPU · tetto", gpu_max: "GPU massima", gpu_floor: "GPU · minimo", gpu_min: "GPU minima",
        note_userspace: "La frequenza GPU manuale di Steam è attiva; i limiti GPU qui valgono solo se è disattivata.",
        learned: "Appreso: CPU {0} MHz. La prossima sessione parte da qui.", forget: "Ricomincia l'apprendimento",
        usually: "Di solito basta: CPU {0} MHz. La frequenza viene ricalcolata di continuo.",
        limits_auto: "Limiti dell'automatico", limits: "Limiti", error: "Errore: {0}", mh_read_err: "impossibile leggere le opzioni di avvio del gioco",
        fps_desc_fixed: "Il limite qui sotto tiene il gioco a questo valore, anche con frequenze fisse.",
        st_idle: "in attesa (caricamento o menu)",
        cores_title: "Core della CPU",
        cores_help: "Premi un core per spegnerlo o accenderlo in questo gioco.",
        cores_all: "Tutti", cores_only_big: "Solo i grandi", cores_only_small: "Solo i piccoli", cores_few: "Grandi + 2",
        cores_auto: "Spegnere i core automaticamente",
        cores_checking: "Verifica in corso…", cores_done: "Completato",
        status_use: "Il gioco usa {0} core su {1}",
        up_button: "Aggiorna alla {0}",
        up_busy: "Download e verifica…",
        up_confirm: "Conferma nella finestra di Decky, nella schermata principale di Steam (dietro il gioco).",
        up_new: "Aparejo {0} disponibile",
        up_check: "Cerca aggiornamenti",
        up_latest: "Hai già l'ultima versione.",
        up_auto: "Cerca gli aggiornamenti da solo",
        up_err: "Impossibile cercare aggiornamenti. Il Wi-Fi è attivo?",
        up_err_sum: "Il file scaricato non ha superato la verifica; nulla è stato installato.",
    },
    ru: {
        mode_off: "Фикс.", lim_gamescope: "Steam", lim_off: "Нет",
        modetxt_off: "Фиксированные частоты: действуют ограничения ниже.",
        modetxt_gpu: "GPU ищет самую низкую частоту, которой хватает игре. CPU остаётся в пределах ниже.",
        modetxt_cpu: "CPU ищет самую низкую частоту, при которой держится цель. GPU остаётся в пределах ниже.",
        modetxt_both: "CPU и GPU ищут самые низкие частоты, при которых держится цель. Экономит больше всего.",
        st_base: "измерение", st_gpu: "настройка GPU", st_down: "поиск минимальной частоты", st_hold: "стабильно", st_recover: "восстановление", st_limit: "на пределе устройства",
        limtxt_gamescope: "Ограничитель Steam (gamescope). Действует сразу и сбрасывается при закрытии игры. Держит только значения, на которые частота экрана делится без остатка (60 Гц: 60, 30, 20, 15); для других выберите MangoHud.",
        limtxt_mangohud: "Невидимый MangoHud внутри игры. Включается и выключается сразу (перезапуск игры нужен только при первом запуске после создания профиля).",
        limtxt_off: "Здесь ничего не ограничивается: игра идёт свободно или по пределу из своих настроек.",
        core_small: "Малые ядра", core_mid: "Средние ядра", core_big: "Большие ядра", cluster: "Кластер {0}", game_n: "Игра {0}",
        loading: "Загрузка…", nogame_title: "Игра не запущена",
        nogame_text: "Запустите игру и вернитесь сюда. Настройки сохраняются для каждой игры и применяются сами при её запуске; в остальное время действует профиль питания Armada.",
        own_label: "Свои настройки", own_on: "Сохранены для этой игры; применяются сами при запуске.", own_off: "Выкл.: действует профиль питания Armada.", own_new: "Новая игра: ничего не меняется, пока вы не выберете что-нибудь здесь.",
        auto_label: "Автоматика", fps_label: "Цель FPS: {0}", fps_none: "FPS: без цели",
        fps_desc_on: "Частоты опускаются до минимальных, при которых держится эта цель.", fps_desc_off: "Без цели ничего не ограничивается, а автоматика GPU следит только за его загрузкой.",
        lock_label: "Ограничивать FPS через",
        mh_method_label: "Тип ограничения MangoHud", mhm_early: "Early: ждёт перед показом каждого кадра. Самая ровная подача кадров (самая плавная картинка), чуть больше задержка ввода. Рекомендуется.", mhm_late: "Late: ждёт после показа каждого кадра. Минимальная задержка ввода, но кадры могут идти чуть менее ровно (по умолчанию в MangoHud).",
        status_fps: "{0} FPS  ·  цель {1}  ·  {2}", status_cpu: "CPU {0} МГц", status_gpu: "GPU {0} МГц  ·  загрузка {1}%", applying: "Применяется…",
        note_fpserr: "Цель FPS не действует: {0}",
        note_mh_pending: "MangoHud ещё не загружен в эту игру: перезапустите игру один раз. До тех пор FPS держит ограничитель Steam.",
        note_lim_fail: "FPS выше цели: выбранный ограничитель не сдерживает эту игру.",
        note_vela: "Игра с Vela: без цели FPS автоматический GPU может немного подтормаживать. С целью каждое снижение проверяется.",
        ceil_suffix: " · потолок", gpu_ceil: "GPU · потолок", gpu_max: "GPU макс.", gpu_floor: "GPU · минимум", gpu_min: "GPU мин.",
        note_userspace: "Ручная частота GPU в Steam включена; ограничения GPU здесь действуют, только когда она выключена.",
        learned: "Выучено: CPU {0} МГц. Следующая сессия начнётся отсюда.", forget: "Начать обучение заново",
        usually: "Обычно хватает: CPU {0} МГц. Частота постоянно пересчитывается.",
        limits_auto: "Пределы автоматики", limits: "Пределы", error: "Ошибка: {0}", mh_read_err: "не удалось прочитать параметры запуска игры",
        fps_desc_fixed: "Ограничитель ниже держит игру на этом значении, даже при фиксированных частотах.",
        st_idle: "ожидание (загрузка или меню)",
        cores_title: "Ядра CPU",
        cores_help: "Нажмите на ядро, чтобы выключить или включить его для этой игры.",
        cores_all: "Все", cores_only_big: "Только большие", cores_only_small: "Только малые", cores_few: "Большие + 2",
        cores_auto: "Выключать ядра автоматически",
        cores_checking: "Проверка…", cores_done: "Готово",
        status_use: "Игра использует {0} из {1} ядер",
        up_button: "Обновить до {0}",
        up_busy: "Загрузка и проверка…",
        up_confirm: "Подтвердите в окне Decky на главном экране Steam (за игрой).",
        up_new: "Доступен Aparejo {0}",
        up_check: "Проверить обновления",
        up_latest: "У вас последняя версия.",
        up_auto: "Проверять обновления автоматически",
        up_err: "Не удалось проверить обновления. Wi-Fi включён?",
        up_err_sum: "Загруженный файл не прошёл проверку; ничего не установлено.",
    },
    ja: {
        mode_off: "固定", lim_gamescope: "Steam", lim_off: "制限なし",
        modetxt_off: "クロック固定：下の上限・下限が適用されます。",
        modetxt_gpu: "GPU がゲームに足りる最低のクロックを探します。CPU は下の上限のままです。",
        modetxt_cpu: "CPU が目標を保てる最低のクロックを探します。GPU は下の上限のままです。",
        modetxt_both: "CPU と GPU が目標を保てる最低のクロックを探します。最も省電力です。",
        st_base: "測定中", st_gpu: "GPU を調整中", st_down: "最低クロックを探索中", st_hold: "安定", st_recover: "回復中", st_limit: "本体の性能上限",
        limtxt_gamescope: "Steam のフレームリミッター（gamescope）。すぐに効き、ゲーム終了時に元に戻ります。保てるのは画面の Hz を割り切れる値だけです（60 Hz：60、30、20、15）。それ以外は MangoHud を使ってください。",
        limtxt_mangohud: "ゲーム内の非表示の MangoHud。すぐにオン・オフできます（プロファイル作成後の最初の起動だけゲームの再起動が必要です）。",
        limtxt_off: "ここでは制限しません。ゲームは自由に、またはゲーム側の設定の上限で動きます。",
        core_small: "小コア", core_mid: "中コア", core_big: "大コア", cluster: "クラスター {0}", game_n: "ゲーム {0}",
        loading: "読み込み中…", nogame_title: "ゲームが起動していません",
        nogame_text: "ゲームを起動してからここに戻ってください。設定はゲームごとに保存され、起動時に自動で適用されます。それ以外は Armada の電源プロファイルが使われます。",
        own_label: "個別設定", own_on: "このゲーム用に保存済み。起動時に自動で適用されます。", own_off: "オフ：Armada の電源プロファイルが適用されます。", own_new: "新しいゲーム：ここで何かを選ぶまで何も変わりません。",
        auto_label: "自動", fps_label: "目標 FPS：{0}", fps_none: "FPS：目標なし",
        fps_desc_on: "この目標を保てる最低のクロックまで下げます。", fps_desc_off: "目標なし：制限はかからず、自動 GPU は使用率だけを見ます。",
        lock_label: "FPS の制限方法",
        mh_method_label: "MangoHud の制限タイプ", mhm_early: "Early：各フレームを表示する前に待機。フレーム間隔が最も均一（最も滑らか）で、入力遅延はやや増えます。推奨。", mhm_late: "Late：各フレームを表示した後に待機。入力遅延は最小ですが、フレーム間隔がやや不均一になることがあります（MangoHud の既定）。",
        status_fps: "{0} FPS  ·  目標 {1}  ·  {2}", status_cpu: "CPU {0} MHz", status_gpu: "GPU {0} MHz  ·  使用率 {1}%", applying: "適用中…",
        note_fpserr: "目標 FPS が効いていません：{0}",
        note_mh_pending: "このゲームにはまだ MangoHud が読み込まれていません。ゲームを一度再起動してください。それまでは Steam のリミッターが FPS を保ちます。",
        note_lim_fail: "FPS が目標を超えています：選んだリミッターがこのゲームを抑えていません。",
        note_vela: "Vela 使用のゲーム：目標 FPS がないと自動 GPU で小さなカクつきが出ることがあります。目標ありでは下げるたびに確認します。",
        ceil_suffix: "・上限", gpu_ceil: "GPU・上限", gpu_max: "GPU 最大", gpu_floor: "GPU・下限", gpu_min: "GPU 最小",
        note_userspace: "Steam の手動 GPU クロックがオンです。ここでの GPU 制限はオフのときだけ有効です。",
        learned: "学習済み：CPU {0} MHz。次回はここから始まります。", forget: "学習をやり直す",
        usually: "通常はこれで十分：CPU {0} MHz。クロックは常に計算し直されます。",
        limits_auto: "自動の範囲", limits: "上限・下限", error: "エラー：{0}", mh_read_err: "ゲームの起動オプションを読み取れませんでした",
        fps_desc_fixed: "下の制限がこの値を保ちます。クロック固定でも有効です。",
        st_idle: "待機中（読み込みまたはメニュー）",
        cores_title: "CPU コア",
        cores_help: "コアを押すと、このゲームでのオン・オフを切り替えます。",
        cores_all: "すべて", cores_only_big: "大コアのみ", cores_only_small: "小コアのみ", cores_few: "大 + 小2",
        cores_auto: "コアを自動でオフにする",
        cores_checking: "確認中…", cores_done: "完了",
        status_use: "ゲームは {1} コア中 {0} コアを使用",
        up_button: "{0} に更新",
        up_busy: "ダウンロードして確認中…",
        up_confirm: "Steam のメイン画面(ゲームの後ろ)に出る Decky の画面で確認してください。",
        up_new: "Aparejo {0} が利用できます",
        up_check: "更新を確認",
        up_latest: "最新バージョンです。",
        up_auto: "更新を自動で確認する",
        up_err: "更新を確認できませんでした。Wi-Fi はオンですか？",
        up_err_sum: "ダウンロードの検証に失敗しました。何もインストールしていません。",
    },
    ko: {
        mode_off: "고정", lim_gamescope: "Steam", lim_off: "제한 없음",
        modetxt_off: "클럭 고정: 아래 한도가 적용됩니다.",
        modetxt_gpu: "GPU가 게임에 충분한 가장 낮은 클럭을 찾습니다. CPU는 아래 한도를 유지합니다.",
        modetxt_cpu: "CPU가 목표를 유지하는 가장 낮은 클럭을 찾습니다. GPU는 아래 한도를 유지합니다.",
        modetxt_both: "CPU와 GPU가 목표를 유지하는 가장 낮은 클럭을 찾습니다. 가장 많이 절약됩니다.",
        st_base: "측정 중", st_gpu: "GPU 조정 중", st_down: "최저 클럭 찾는 중", st_hold: "안정", st_recover: "복구 중", st_limit: "기기 성능 한계",
        limtxt_gamescope: "Steam 프레임 제한(gamescope). 즉시 적용되며 게임을 닫으면 원래대로 돌아갑니다. 화면 Hz가 나누어떨어지는 값만 유지합니다(60Hz: 60, 30, 20, 15). 다른 값은 MangoHud를 사용하세요.",
        limtxt_mangohud: "게임 안의 보이지 않는 MangoHud. 즉시 켜고 끌 수 있습니다(프로필을 만든 뒤 첫 실행만 게임을 다시 시작해야 합니다).",
        limtxt_off: "여기서는 제한하지 않습니다. 게임이 자유롭게 또는 게임 자체 설정의 한도로 실행됩니다.",
        core_small: "작은 코어", core_mid: "중간 코어", core_big: "큰 코어", cluster: "클러스터 {0}", game_n: "게임 {0}",
        loading: "불러오는 중…", nogame_title: "실행 중인 게임 없음",
        nogame_text: "게임을 실행한 뒤 여기로 돌아오세요. 설정은 게임별로 저장되며 실행 시 자동으로 적용됩니다. 그 외에는 Armada 전원 프로필이 적용됩니다.",
        own_label: "개별 설정", own_on: "이 게임에 저장됨. 실행 시 자동으로 적용됩니다.", own_off: "꺼짐: Armada 전원 프로필이 적용됩니다.", own_new: "새 게임: 여기서 무언가를 선택하기 전에는 아무것도 바뀌지 않습니다.",
        auto_label: "자동", fps_label: "목표 FPS: {0}", fps_none: "FPS: 목표 없음",
        fps_desc_on: "이 목표를 유지하는 가장 낮은 클럭까지 내립니다.", fps_desc_off: "목표 없음: 제한이 없으며 자동 GPU는 사용률만 따릅니다.",
        lock_label: "FPS 제한 방식",
        mh_method_label: "MangoHud 제한 유형", mhm_early: "Early: 각 프레임을 표시하기 전에 대기. 프레임 간격이 가장 고르고(가장 부드러움) 입력 지연이 약간 늘어납니다. 권장.", mhm_late: "Late: 각 프레임을 표시한 후에 대기. 입력 지연이 가장 적지만 프레임 간격이 조금 덜 고를 수 있습니다(MangoHud 기본값).",
        status_fps: "{0} FPS  ·  목표 {1}  ·  {2}", status_cpu: "CPU {0} MHz", status_gpu: "GPU {0} MHz  ·  사용률 {1}%", applying: "적용 중…",
        note_fpserr: "목표 FPS가 적용되지 않음: {0}",
        note_mh_pending: "이 게임에는 아직 MangoHud가 로드되지 않았습니다. 게임을 한 번 다시 시작하세요. 그동안은 Steam 제한이 FPS를 유지합니다.",
        note_lim_fail: "FPS가 목표를 넘었습니다: 선택한 제한이 이 게임을 막지 못하고 있습니다.",
        note_vela: "Vela 게임: 목표 FPS가 없으면 자동 GPU에서 약간 끊길 수 있습니다. 목표가 있으면 내릴 때마다 확인합니다.",
        ceil_suffix: " · 상한", gpu_ceil: "GPU · 상한", gpu_max: "GPU 최대", gpu_floor: "GPU · 하한", gpu_min: "GPU 최소",
        note_userspace: "Steam 수동 GPU 클럭이 켜져 있습니다. 여기의 GPU 한도는 꺼져 있을 때만 적용됩니다.",
        learned: "학습됨: CPU {0} MHz. 다음 세션은 여기서 시작합니다.", forget: "학습 다시 시작",
        usually: "보통 이 정도면 충분: CPU {0} MHz. 클럭은 계속 다시 계산됩니다.",
        limits_auto: "자동 한도", limits: "한도", error: "오류: {0}", mh_read_err: "게임 실행 옵션을 읽을 수 없습니다",
        fps_desc_fixed: "아래 제한이 이 값을 유지합니다. 클럭 고정에서도 적용됩니다.",
        st_idle: "대기 중(로딩 또는 메뉴)",
        cores_title: "CPU 코어",
        cores_help: "코어를 누르면 이 게임에서 끄거나 켭니다.",
        cores_all: "전체", cores_only_big: "큰 코어만", cores_only_small: "작은 코어만", cores_few: "큰 코어 + 2",
        cores_auto: "코어 자동으로 끄기",
        cores_checking: "확인 중…", cores_done: "완료",
        status_use: "게임이 {1}개 중 {0}개 코어 사용",
        up_button: "{0}(으)로 업데이트",
        up_busy: "다운로드 및 확인 중…",
        up_confirm: "Steam 기본 화면(게임 뒤)에 있는 Decky 창에서 확인하세요.",
        up_new: "Aparejo {0} 사용 가능",
        up_check: "업데이트 확인",
        up_latest: "최신 버전입니다.",
        up_auto: "자동으로 업데이트 확인",
        up_err: "업데이트를 확인할 수 없습니다. Wi-Fi가 켜져 있나요?",
        up_err_sum: "다운로드한 파일이 검증을 통과하지 못했습니다. 아무것도 설치하지 않았습니다.",
    },
    zh: {
        mode_off: "固定", lim_gamescope: "Steam", lim_off: "不限制",
        modetxt_off: "固定频率：使用下方的限制。",
        modetxt_gpu: "GPU 寻找足以运行游戏的最低频率。CPU 保持下方的限制。",
        modetxt_cpu: "CPU 寻找能维持目标的最低频率。GPU 保持下方的限制。",
        modetxt_both: "CPU 和 GPU 寻找能维持目标的最低频率。最省电。",
        st_base: "测量中", st_gpu: "调整 GPU", st_down: "寻找最低频率", st_hold: "稳定", st_recover: "恢复中", st_limit: "已达设备性能上限",
        limtxt_gamescope: "Steam 帧率限制（gamescope）。立即生效，游戏关闭后恢复原状。只能稳定在能整除屏幕刷新率的数值（60 Hz：60、30、20、15）；其他数值请用 MangoHud。",
        limtxt_mangohud: "游戏内隐藏的 MangoHud。可即时开关（仅在创建配置后的首次启动需要重启游戏）。",
        limtxt_off: "此处不做限制：游戏自由运行，或使用其自身设置的上限。",
        core_small: "小核", core_mid: "中核", core_big: "大核", cluster: "集群 {0}", game_n: "游戏 {0}",
        loading: "加载中…", nogame_title: "没有正在运行的游戏",
        nogame_text: "打开一个游戏后再回到这里。设置按游戏保存，启动时自动生效；其余时间使用 Armada 的电源配置。",
        own_label: "独立设置", own_on: "已为此游戏保存；启动时自动生效。", own_off: "关闭：使用 Armada 的电源配置。", own_new: "新游戏：在此处作出选择之前，不会更改任何内容。",
        auto_label: "自动", fps_label: "目标 FPS：{0}", fps_none: "FPS：无目标",
        fps_desc_on: "频率会降到能维持此目标的最低值。", fps_desc_off: "无目标：不做限制，自动 GPU 只根据占用率调整。",
        lock_label: "FPS 限制方式",
        mh_method_label: "MangoHud 限制类型", mhm_early: "Early：在显示每一帧之前等待。帧间隔最均匀（画面最流畅），输入延迟略高。推荐。", mhm_late: "Late：在显示每一帧之后等待。输入延迟最低，但帧间隔可能略不均匀（MangoHud 默认）。",
        status_fps: "{0} FPS  ·  目标 {1}  ·  {2}", status_cpu: "CPU {0} MHz", status_gpu: "GPU {0} MHz  ·  占用 {1}%", applying: "正在应用…",
        note_fpserr: "目标 FPS 未生效：{0}",
        note_mh_pending: "此游戏尚未加载 MangoHud：请重启游戏一次。在此之前由 Steam 限制器维持 FPS。",
        note_lim_fail: "FPS 超出目标：所选的限制方式没有限住此游戏。",
        note_vela: "使用 Vela 的游戏：没有目标 FPS 时自动 GPU 可能会轻微卡顿。有目标时每次降频都会检查。",
        ceil_suffix: " · 上限", gpu_ceil: "GPU · 上限", gpu_max: "GPU 最高", gpu_floor: "GPU · 下限", gpu_min: "GPU 最低",
        note_userspace: "Steam 的手动 GPU 频率已开启；此处的 GPU 限制仅在其关闭时有效。",
        learned: "已学习：CPU {0} MHz。下次从这里开始。", forget: "重新学习",
        usually: "通常够用：CPU {0} MHz。频率会持续重新计算。",
        limits_auto: "自动范围", limits: "限制", error: "错误：{0}", mh_read_err: "无法读取游戏的启动选项",
        fps_desc_fixed: "下方的限制会让游戏保持此帧率，固定频率时也有效。",
        st_idle: "等待中（加载或菜单）",
        cores_title: "CPU 核心",
        cores_help: "按下某个核心即可为此游戏关闭或开启它。",
        cores_all: "全部", cores_only_big: "仅大核", cores_only_small: "仅小核", cores_few: "大核 + 2 小核",
        cores_auto: "自动关闭核心",
        cores_checking: "检测中…", cores_done: "已完成",
        status_use: "游戏使用 {1} 个核心中的 {0} 个",
        up_button: "更新到 {0}",
        up_busy: "正在下载并校验…",
        up_confirm: "请在 Steam 主界面(游戏后面)的 Decky 窗口中确认。",
        up_new: "Aparejo {0} 可用",
        up_check: "检查更新",
        up_latest: "已是最新版本。",
        up_auto: "自动检查更新",
        up_err: "无法检查更新。Wi-Fi 是否已开启？",
        up_err_sum: "下载的文件未通过校验；未安装任何内容。",
    },
};
// Steam's language names -> ours
const STEAM_LANGS = {
    english: "en", brazilian: "pt", portuguese: "pt", spanish: "es", latam: "es", french: "fr", german: "de",
    italian: "it", russian: "ru", ukrainian: "ru", japanese: "ja", koreana: "ko", schinese: "zh", tchinese: "zh",
};
let LANG = (() => {
    const fromUrl = new URLSearchParams(window.location.search).get("LANGUAGE");
    if (fromUrl && STEAM_LANGS[fromUrl]) return STEAM_LANGS[fromUrl];
    const nav = String(navigator.language || "en").slice(0, 2).toLowerCase();
    return STRINGS[nav] ? nav : "en";
})();
try {
    Promise.resolve(SteamClient.Settings.GetCurrentLanguage()).then((l) => { if (STEAM_LANGS[l]) LANG = STEAM_LANGS[l]; }).catch(() => { });
} catch (e) { }
function t(key, ...args) {
    const s = (STRINGS[LANG] && STRINGS[LANG][key]) ?? STRINGS.en[key] ?? key;
    return s.replace(/\{(\d)\}/g, (_, i) => String(args[Number(i)] ?? ""));
}

// Every choice is a notched slider, like Steam's own Performance tab: a dropdown opens its menu over the library
// and closes the quick access panel (2026-11-18), so the plugin had to be opened again after each pick.
const MODE_IDS = ["off", "gpu", "cpu", "both"];
const modeOptions = () => [
    { data: "off", label: t("mode_off") },
    { data: "gpu", label: "GPU" },
    { data: "cpu", label: "CPU" },
    { data: "both", label: "CPU + GPU" },
];
const LIMITER_IDS = ["gamescope", "mangohud", "off"];
const limiterOptions = () => [
    { data: "gamescope", label: t("lim_gamescope") },
    { data: "mangohud", label: "MangoHud" },
    { data: "off", label: t("lim_off") },
];
const limiterOf = (cfg) => (cfg && LIMITER_IDS.includes(cfg.limiter) ? cfg.limiter : "gamescope");
// MangoHud's fps_limit_method (0.8.4 on the Odin has only these two)
const MH_METHOD_IDS = ["early", "late"];
const mhMethodOptions = () => [
    { data: "early", label: "Early" },
    { data: "late", label: "Late" },
];
const mhMethodOf = (cfg) => (cfg && MH_METHOD_IDS.includes(cfg.mh_method) ? cfg.mh_method : "early");
const MH_RX = /MANGOHUD=1 MANGOHUD_CONFIGFILE=\S+\/mangohud\/\d+\.conf ?/g;

// The game's launch options through Steam's own API (the way its Properties page reads them).
function launchOptions(appid) {
    return new Promise((resolve) => {
        let done = false, reg = null;
        const finish = (value) => {
            if (done) return;
            done = true;
            setTimeout(() => { try { reg && reg.unregister(); } catch (e) { } }, 0);
            resolve(value);
        };
        try {
            reg = SteamClient.Apps.RegisterForAppDetails(Number(appid), (d) => finish(typeof d?.strLaunchOptions === "string" ? d.strLaunchOptions : null));
        } catch (e) { finish(null); }
        setTimeout(() => finish(null), 5000);
    });
}

// Adds or removes the MangoHud limiter (its env vars) at the start of the game's launch options. Where the system
// runs launch.sh it only removes what older versions added.
async function setMangohudLaunch(appid, on, mh) {
    const cur = await launchOptions(appid);
    if (cur === null) throw new Error(t("mh_read_err"));
    const rest = cur.replace(MH_RX, "").trim();
    let next = rest;
    if (on && !mh.wrapper) {
        const prefix = `${mh.env}${mh.dir}/${appid}.conf `;
        next = prefix + (!rest ? "%command%" : (rest.includes("%command%") ? rest : `%command% ${rest}`));
    }
    if (next !== cur) SteamClient.Apps.SetAppLaunchOptions(Number(appid), next);
}

// Steam's own frame limit, as the quick access menu's Performance tab sets it on Armada: two client settings,
// "Disable frame limit" (gamescope_disable_framelimit, must be off) and the app's target framerate
// (gamescope_app_target_framerate). Measured 2026-11-18, Yakuza uncapped: gamescope's limiter came on
// (GAMESCOPE_LIMITER_FEEDBACK 1), 9.4 -> 6.4 W. Writing GAMESCOPE_FPS_LIMIT, or the perf store's SetFPSLimit, did
// nothing here.
const clientSetting = (name) => window.settingsStore?.GetClientSetting?.(name)?.[0];
const setClientSetting = (name, value) => window.settingsStore.GetClientSetting(name)[1](value);

// These settings belong to Steam's active performance profile: the global one, or the game's own when it has one.
// Steam puts the other profile's values in them a moment after it reports the change.
const PROFILE_SETTLE_MS = 2000;
const steamProfile = { id: null, since: 0, reg: null };
// active_profile_game_id (4) of CMsgSystemPerfState; a non-Steam game's is over 2^53, so it stays text
function activeProfile(message) {
    const bytes = typeof message === "string" ? Uint8Array.from(atob(message), (c) => c.charCodeAt(0)) : new Uint8Array(message);
    let i = 0;
    const varint = () => {
        let value = 0n;
        for (let shift = 0n; i < bytes.length; shift += 7n) {
            const b = bytes[i++];
            value |= BigInt(b & 127) << shift;
            if (b < 128) break;
        }
        return value;
    };
    while (i < bytes.length) {
        const tag = Number(varint());
        const type = tag & 7;
        if (type === 0) {
            const value = varint();
            if (tag >> 3 === 4) return String(value);
        }
        else if (type === 2) { const size = Number(varint()); i += size; }
        else if (type === 1) i += 8;
        else if (type === 5) i += 4;
        else break;
    }
    return null;
}
function watchSteamProfile() {
    try {
        steamProfile.reg?.unregister();
        steamProfile.reg = SteamClient.System.Perf.RegisterForStateChanges((message) => {
            const id = activeProfile(message);
            if (id !== steamProfile.id) { steamProfile.id = id; steamProfile.since = Date.now(); }
        });
    } catch (e) { }
}

// While a game with an FPS target runs (gamescope limiter, or MangoHud not loaded yet), Steam's frame limit is set
// to the target; what was there before is put back when the game ends or the profile changes. It is kept per Steam
// profile, and in storage: Steam can restart meanwhile, and a game's own profile can only be written while it is
// active, so once the game closed its limit is put back the next time it runs without this lock.
const LIMITS_KEY = "aparejo-steam-limits";
function steamLimit(want) {
    const id = steamProfile.id;
    if (!id || Date.now() - steamProfile.since < PROFILE_SETTLE_MS) return;
    const target = clientSetting("gamescope_app_target_framerate"), disable = clientSetting("gamescope_disable_framelimit");
    if (typeof target !== "number" || typeof disable !== "boolean") return;
    const all = JSON.parse(localStorage.getItem(LIMITS_KEY) || "{}");
    const saved = all[id];
    const store = () => localStorage.setItem(LIMITS_KEY, JSON.stringify(all));
    if (want) {
        if (saved?.set !== want) {
            all[id] = { target, disable, ...saved, set: want };
            store();
        }
        if (target !== want) setClientSetting("gamescope_app_target_framerate", want);
        if (disable) setClientSetting("gamescope_disable_framelimit", false);
    }
    else if (saved) {
        if (target === saved.set) {  // else the player changed it since
            if (target !== saved.target) setClientSetting("gamescope_app_target_framerate", saved.target);
            if (saved.disable && !disable) setClientSetting("gamescope_disable_framelimit", true);
        }
        delete all[id];
        store();
    }
}
async function limitTick() {
    let s;
    try { s = await call("get_state"); } catch (e) { return; }
    updateToast(s.update);
    const lim = s.limiter || {};
    const want = (lim.kind === "gamescope" || lim.kind === "mangohud-pending") && lim.fps ? lim.fps : 0;
    // profiles made before 0.2.6 have no layer in their launch options yet: add it once (from the next launch)
    if (s.active && s.games && wantsMangohud(s.games[s.active]) && s.mangohud && !layerAsked[s.active]) {
        layerAsked[s.active] = true;
        setMangohudLaunch(s.active, true, s.mangohud).catch(() => { layerAsked[s.active] = false; });
    }
    try { steamLimit(want); } catch (e) { }
}

// Every game with a profile gets the (invisible, unlimited) MangoHud layer in its launch options, so MangoHud's
// FPS lock can go on, off or change value with the game running (the layer re-reads its config file). A layer can
// only be loaded when the game starts: the first launch after the profile is made has none yet. The settings a game
// gets by itself the first time it is opened change nothing, this included, until something is chosen in them.
const isUntouched = (cfg) => !!cfg && cfg.untouched === true;
const wantsMangohud = (cfg) => !!cfg && !isUntouched(cfg);
const layerAsked = {};

// Same rule as the backend's game_mode(): profiles saved before 0.1.7 have no mode.
function modeOf(cfg) {
    if (!cfg) return "off";
    if (MODE_IDS.includes(cfg.mode)) return cfg.mode;
    if (cfg.fps_target) return "both";
    return cfg.gpu_auto ? "gpu" : "off";
}

function nearestIndex(freqs, value) {
    let best = 0;
    for (let i = 0; i < freqs.length; i++) {
        if (freqs[i] <= value) best = i;
    }
    return best;
}

function clusterLabel(policies, index) {
    if (policies.length === 2) return index === 0 ? t("core_small") : t("core_big");
    if (policies.length === 3) return [t("core_small"), t("core_mid"), t("core_big")][index];
    if (policies.length === 4) return [t("core_small"), t("core_mid"), t("core_mid"), t("core_big")][index]; // 8 Gen 3: its mid cores have two clocks
    return t("cluster", index + 1);
}

function cpusText(cpus) {
    const list = String(cpus || "").split(/\s+/).filter(Boolean).map(Number);
    if (list.length > 1 && list[list.length - 1] - list[0] === list.length - 1) return `${list[0]}-${list[list.length - 1]}`;
    return list.join(",");
}

function runningGame(state) {
    const app = DFL.Router?.MainRunningApp || window.Router?.MainRunningApp;
    const running = state?.running || [];
    const uiId = app?.appid != null ? String(app.appid) : null;
    let appid = null;
    if (uiId && running.includes(uiId)) appid = uiId;
    else if (running.length === 1) appid = running[0];
    else if (uiId && running.length === 0) appid = null;
    else if (uiId) appid = uiId;
    if (!appid) return null;
    const name = (app && String(app.appid) === appid ? app.display_name : null)
        || state?.games?.[appid]?.name || t("game_n", appid);
    return { appid, name };
}

function defaultsFromNow(state, name) {
    const cpu = {};
    for (const p of state.policies) cpu[String(p.id)] = p.max;
    const cfg = { enabled: true, name, cpu, mode: "off" };
    if (state.gpu) {
        cfg.gpu_max = state.gpu.max;
        cfg.gpu_min = state.gpu.min;
    }
    return cfg;
}

function Row({ children }) {
    return h(DFL.PanelSectionRow, { children });
}

function Note({ children, warn }) {
    return h("div", { style: { fontSize: "12px", color: warn ? "#e8b44a" : "#9aa3ad", padding: "2px 0 6px", lineHeight: "16px" }, children });
}

// A small panel with the live numbers of the running game.
function Status({ lines }) {
    return h(Row, { children: h("div", {
        style: { background: "rgba(255,255,255,0.06)", borderRadius: "6px", padding: "8px 10px", margin: "4px 0 8px",
            fontSize: "12px", lineHeight: "18px", color: "#dfe3e6" },
        children: lines.map((l, i) => h("div", { style: i === 0 ? { fontSize: "14px", fontWeight: 600 } : { color: "#9aa3ad" }, children: l }, i)),
    }) });
}

function ChoiceSlider({ label, description, options, value, onChange }) {
    const idx = Math.max(0, options.findIndex((o) => o.data === value));
    return h(Row, { children: h(DFL.SliderField, {
        label, description, value: idx, min: 0, max: Math.max(options.length - 1, 1), step: 1,
        notchCount: options.length, notchLabels: options.map((o, i) => ({ notchIndex: i, label: o.label, value: i })),
        notchTicksVisible: true, showValue: false, childrenContainerWidth: "max",
        onChange: (i) => {
            const o = options[Math.min(Math.max(Math.round(i), 0), options.length - 1)];
            if (o && o.data !== value) onChange(o.data);
        },
    }) });
}

// ---- CPU cores: one tile per core, filled by how busy it is; press to turn it off or on for this game ----
const CORE_COLORS = ["#58b7a4", "#6aa6f0", "#b08cf0"];
function Chip({ text, on, onPick }) {
    const [focus, setFocus] = useState(false);
    return h(DFL.Focusable, { onActivate: onPick, onClick: onPick, onGamepadFocus: () => setFocus(true), onGamepadBlur: () => setFocus(false), noFocusRing: true,
        style: { flex: "1 1 0", minWidth: 0, height: "30px", padding: "0 4px", borderRadius: "15px", boxSizing: "border-box", display: "flex", alignItems: "center", justifyContent: "center",
            fontSize: "11px", textAlign: "center", lineHeight: "12px", color: on ? "#10151a" : "#dfe3e6", background: on ? "#dfe3e6" : "rgba(255,255,255,0.09)", border: focus ? "2px solid #fff" : "2px solid transparent" }, children: text });
}
function CoreTile({ core, color, off, auto, onToggle }) {
    const [focus, setFocus] = useState(false);
    const busy = off || auto ? 0 : Math.round((core.busy || 0) * 100);
    const dark = off || auto;
    return h(DFL.Focusable, {
        onActivate: onToggle, onClick: onToggle,
        onGamepadFocus: () => setFocus(true), onGamepadBlur: () => setFocus(false), noFocusRing: true,
        style: { position: "relative", flex: "1 1 0", minWidth: 0, height: "46px", borderRadius: "7px", overflow: "hidden", boxSizing: "border-box",
            background: dark ? "rgba(255,255,255,0.03)" : "rgba(255,255,255,0.09)",
            border: focus ? "2px solid #fff" : dark ? `1px dashed ${auto ? "#e8b44a" : "rgba(255,255,255,0.28)"}` : "1px solid rgba(255,255,255,0.10)",
            transition: "background 150ms" },
        children: [
            h("div", { style: { position: "absolute", left: 0, right: 0, bottom: 0, height: `${busy}%`, background: color, opacity: 0.55, transition: "height 600ms" } }, "fill"),
            h("div", { style: { position: "relative", height: "100%", display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", lineHeight: "15px" }, children: [
                h("div", { style: { fontSize: "15px", fontWeight: 700, color: dark ? "#6d757d" : "#fff" }, children: String(core.id) }, "n"),
                h("div", { style: { fontSize: "10px", color: dark ? (auto ? "#e8b44a" : "#6d757d") : "#dfe3e6" }, children: dark ? (auto ? "auto" : "off") : `${busy}%` }, "u"),
            ] }, "txt"),
        ],
    });
}
function CoreGrid({ policies, cores, sets, off, auto, onChange }) {
    const present = cores.map((c) => c.id);
    const toggle = (id) => {
        const next = off.includes(id) ? off.filter((c) => c !== id) : [...off, id].sort((a, b) => a - b);
        if (present.length - next.length >= 2) onChange(next);
    };
    // one tap sets, worked out by the backend from what Armada says about this chip
    const chips = sets.length ? h(DFL.Focusable, { "flow-children": "row", style: { display: "flex", gap: "5px" }, children: sets.map(([k, set]) =>
        h(Chip, { text: t("cores_" + k), on: set.join() === off.join(), onPick: () => { if (set.join() !== off.join()) onChange(set); } }, k)) }, "chips") : null;
    return h(Row, { children: h("div", { style: { display: "flex", flexDirection: "column", gap: "8px", padding: "2px 0 6px" }, children: [chips, ...policies.map((p, i) => {
        const ids = String(p.cpus || "").split(/\s+/).filter(Boolean).map(Number).filter((c) => present.includes(c));
        const on = ids.filter((c) => !off.includes(c) && !auto.includes(c)).length;
        return h("div", { children: [
            h("div", { style: { display: "flex", justifyContent: "space-between", fontSize: "12px", color: "#9aa3ad", marginBottom: "4px" }, children: [
                h("span", { children: clusterLabel(policies, i) }, "l"), h("span", { children: `${on}/${ids.length}` }, "c")] }, "head"),
            h(DFL.Focusable, { "flow-children": "row", style: { display: "flex", gap: "5px" }, children: ids.map((id) => h(CoreTile, {
                core: cores.find((c) => c.id === id), color: CORE_COLORS[i % CORE_COLORS.length], off: off.includes(id),
                auto: !off.includes(id) && auto.includes(id), onToggle: () => toggle(id),
            }, id)) }, "tiles"),
        ] }, p.id);
    })] }) });
}

// ---- updates: the backend looks at the project's releases once a day; installing goes through Decky's own dialog ----
function Updates({ update, full, onState }) {
    const [busy, setBusy] = useState(false);
    const [msg, setMsg] = useState("");
    if (!update) return null;
    const errText = (e) => t(e === "checksum" || e === "bad_zip" ? "up_err_sum" : "up_err");
    const install = async () => {
        if (busy) return;
        setBusy(true); setMsg(t("up_busy"));
        try {
            const r = await call("update_prepare");
            if (r.error) setMsg(errText(r.error));
            else {
                // 2 = update, in Decky's PluginInstallType
                await window.DeckyBackend.call("utilities/install_plugin", r.ok.url, r.ok.name, r.ok.version, r.ok.hash, 2);
                setMsg(t("up_confirm"));
            }
        } catch (e) { setMsg(t("error", String(e))); }
        setBusy(false);
    };
    const check = async () => {
        if (busy) return;
        setBusy(true); setMsg("…");
        try { const u = await call("update_check"); onState(u); setMsg(u.error ? errText(u.error) : u.available ? "" : t("up_latest")); }
        catch (e) { setMsg(t("error", String(e))); }
        setBusy(false);
    };
    const rows = [];
    if (update.available) rows.push(h(Row, { children: h(DFL.ButtonItem, { layout: "below", description: msg || t("up_new", update.latest), disabled: busy, onClick: install, children: t("up_button", update.latest) }) }, "go"));
    else if (full) rows.push(h(Row, { children: h(DFL.ButtonItem, { layout: "below", description: msg || undefined, disabled: busy, onClick: check, children: t("up_check") }) }, "check"));
    if (full) rows.push(h(Row, { children: h(DFL.ToggleField, { label: t("up_auto"), checked: update.auto, onChange: (on) => call("update_auto", on).then(onState).catch(() => { }) }) }, "auto"));
    return rows.length ? h(DFL.PanelSection, { title: full ? `Aparejo ${update.installed}` : undefined, children: rows }) : null;
}
function updateToast(update) {
    try {
        if (!update || !update.available || !toaster || localStorage.getItem("aparejo-told") === update.latest) return;
        localStorage.setItem("aparejo-told", update.latest);
        toaster.toast({ title: "Aparejo", body: t("up_new", update.latest) });
    } catch (e) { }
}

function FreqSlider({ label, freqs, value, onChange, toMhz }) {
    const idx = nearestIndex(freqs, value);
    return h(Row, { children: h(DFL.SliderField, {
        label: `${label}: ${toMhz(freqs[idx])} MHz`,
        value: idx, min: 0, max: Math.max(freqs.length - 1, 1), step: 1,
        childrenContainerWidth: "max",
        onChange: (i) => { const n = Math.min(Math.max(Math.round(i), 0), freqs.length - 1); if (n !== idx) onChange(freqs[n]); },
    }) });
}

function Content() {
    const [state, setState] = useState(null);
    const [error, setError] = useState("");
    const [draft, setDraft] = useState(null);
    const saveTimer = useRef(null);
    const pending = useRef(null);
    const lastJson = useRef("");

    // redraw only when something changed
    const refresh = () => call("get_state").then((s) => {
        const json = JSON.stringify(s);
        if (json !== lastJson.current) { lastJson.current = json; setState(s); }
        setError("");
    }).catch((e) => setError(String(e)));

    useEffect(() => {
        refresh();
        const timer = setInterval(refresh, 2000);
        return () => {
            clearInterval(timer);
            if (saveTimer.current) {
                clearTimeout(saveTimer.current);
                if (pending.current) call("save_game", pending.current.appid, pending.current.cfg).catch(() => { });
            }
        };
    }, []);

    if (!state) return h(DFL.PanelSection, { children: h(Row, { children: h(Note, { children: error || t("loading") }) }) });

    const onUpdate = (u) => setState((s) => ({ ...s, update: u }));
    const upTop = state.update?.available ? h(Updates, { update: state.update, onState: onUpdate }, "uptop") : null;
    const upEnd = h(Updates, { update: { ...state.update, available: false }, full: true, onState: onUpdate }, "upend");
    const game = runningGame(state);
    if (!game) {
        return hs(SP_JSX.Fragment, { children: [upTop, h(DFL.PanelSection, { title: t("nogame_title"), children: h(Row, { children: h(Note, {
            children: t("nogame_text"),
        }) }) }, "nogame"), upEnd] });
    }

    const saved = state.games[game.appid];
    const cfg = draft && draft.appid === game.appid ? draft.cfg : saved;

    const queueSave = (next) => {
        const appid = game.appid;
        setDraft({ appid, cfg: next });
        pending.current = { appid, cfg: next };
        if (saveTimer.current) clearTimeout(saveTimer.current);
        saveTimer.current = setTimeout(() => {
            saveTimer.current = null;
            const job = pending.current;
            pending.current = null;
            const before = wantsMangohud(state.games[job.appid]);
            call("save_game", job.appid, job.cfg).then((s) => {
                lastJson.current = JSON.stringify(s);
                setState(s); setError("");
                const after = wantsMangohud(s.games[job.appid]);
                if (after !== before && s.mangohud) {
                    setMangohudLaunch(job.appid, after, s.mangohud).catch((e) => setError(String(e)));
                }
            }).catch((e) => setError(String(e)));
        }, 400);
    };
    // the first choice in a new game's settings: from there on they are the clocks as they are now, plus that choice
    const untouched = isUntouched(cfg);
    const save = (changes) => {
        const base = untouched ? defaultsFromNow(state, game.name) : cfg;
        queueSave({ ...base, name: game.name, ...changes, ...(changes.cpu ? { cpu: { ...base.cpu, ...changes.cpu } } : {}) });
    };

    const enabled = !!cfg && cfg.enabled !== false;
    const main = [h(Row, { children: h(DFL.ToggleField, {
        label: t("own_label"),
        description: t(!enabled ? "own_off" : untouched ? "own_new" : "own_on"),
        checked: enabled,
        onChange: (on) => {
            if (on) queueSave({ ...(saved || defaultsFromNow(state, game.name)), enabled: true, name: game.name });
            else if (saved) queueSave({ ...saved, enabled: false });
        },
    }) }, "toggle")];
    const sections = [upTop];

    if (enabled) {
        const mode = modeOf(cfg);
        const cpuAuto = mode === "cpu" || mode === "both";
        const gpuAuto = mode === "gpu" || mode === "both";
        const target = cfg.fps_target || 0;
        const lim = limiterOf(cfg);

        // FPS and its lock: their own, whatever is automatic. 0 = none (the automatic CPU needs one)
        const minFps = cpuAuto ? 10 : 0;
        main.push(h(Row, { children: h(DFL.SliderField, {
            label: target ? t("fps_label", target) : t("fps_none"),
            description: !target ? t("fps_desc_off") : mode === "off" ? (lim === "off" ? undefined : t("fps_desc_fixed")) : t("fps_desc_on"),
            value: Math.max(target, minFps), min: minFps, max: 200, step: 1, showValue: false,
            notchCount: 5, notchLabels: [0, 50, 100, 150, 200].map((n, i) => ({ notchIndex: i, label: String(n), value: n })),
            notchTicksVisible: true, childrenContainerWidth: "max",
            // 1-9 are no target: with the D-pad one step from 0 would be saved as none and snap back to 0, so a step
            // up from 0 goes straight to 10 and a step down from 10 to none
            onChange: (n) => { let v = Math.round(n); if (v > 0 && v < 10) v = v > target ? 10 : 0; if (v !== target) save({ fps_target: v || undefined }); },
        }) }, "fps"));
        if (target) {
            main.push(h(ChoiceSlider, {
                label: t("lock_label"), description: t("limtxt_" + lim), options: limiterOptions(), value: lim,
                onChange: (l) => save({ limiter: l }),
            }, "limiter"));
            if (lim === "mangohud") {
                const mhm = mhMethodOf(cfg);
                main.push(h(ChoiceSlider, {
                    label: t("mh_method_label"), description: t("mhm_" + mhm), options: mhMethodOptions(), value: mhm,
                    onChange: (m) => save({ mh_method: m }),
                }, "mh_method"));
            }
        }

        main.push(h(ChoiceSlider, {
            label: t("auto_label"), description: t("modetxt_" + mode), options: modeOptions(), value: mode,
            onChange: (m) => {
                const needsTarget = m === "cpu" || m === "both";
                save({ mode: m, gpu_auto: undefined, fps_target: needsTarget && !target ? 30 : (target || undefined) });
            },
        }, "mode"));

        // live numbers
        const live = state.active === game.appid;
        const lines = [];
        const f = state.fps && state.fps.appid === game.appid ? state.fps : null;
        if (f) {
            lines.push(t("status_fps", f.fps, f.target, t("st_" + f.state)));
            lines.push(t("status_cpu", state.policies.map((p) => f.cpu[String(p.id)]).filter(Boolean).join(" / ")));
        }
        else if (state.live_fps && state.live_fps.appid === game.appid) {
            lines.push(t("status_fps", state.live_fps.fps, state.live_fps.target, "").replace(/\s*·\s*$/, ""));
        }
        if (gpuAuto && state.auto && state.auto.appid === game.appid) {
            lines.push(t("status_gpu", state.auto.mhz, Math.round(state.auto.busy * 100)));
        }
        if (state.usage && live) lines.push(t("status_use", state.usage.cores, state.cores.filter((c) => c.on).length));
        if (!live) lines.splice(0, lines.length, ...(untouched ? [] : [t("applying")]));
        if (lines.length) main.push(h(Status, { lines }, "status"));

        const notes = [];
        if (target && state.fps_error) notes.push(t("note_fpserr", state.fps_error));
        if (state.limiter && state.limiter.appid === game.appid && state.limiter.kind === "mangohud-pending") {
            notes.push(t("note_mh_pending"));
        }
        if (state.limiter && state.limiter.appid === game.appid && state.limiter.holds === false) {
            notes.push(t("note_lim_fail"));
        }
        if (gpuAuto && !target && (state.vela || []).includes(game.appid)) {
            notes.push(t("note_vela"));
        }
        for (const [i, n] of notes.entries()) main.push(h(Row, { children: h(Note, { warn: true, children: n }) }, `note${i}`));

        sections.push(h(DFL.PanelSection, { title: game.name, children: main }, "game"));

        // the cores of this game
        if (state.cores && state.cores.length) {
            const off = cfg.cores_off || [];
            const ca = cpuAuto && cfg.cores_auto !== false && state.core_auto && state.core_auto.appid === game.appid ? state.core_auto : null;
            const autoOff = ca ? state.cores.filter((c) => !c.on && ca.off.includes(c.id)).map((c) => c.id) : [];
            const rows = [h(CoreGrid, { policies: state.policies, cores: state.cores, sets: state.core_sets || [], off, auto: autoOff, onChange: (next) => save({ cores_off: next }) }, "grid"),
                h(Row, { children: h(Note, { children: t("cores_help") }) }, "help")];
            if (cpuAuto && state.core_tests !== false) {
                // while the tests of this start are due or running: checking; once none is left: done
                const desc = !ca ? undefined : ca.done ? t("cores_done") : t("cores_checking");
                rows.push(h(Row, { children: h(DFL.ToggleField, { label: t("cores_auto"), description: desc, checked: cfg.cores_auto !== false, onChange: (on) => save({ cores_auto: on }) }) }, "auto"));
            }
            sections.push(h(DFL.PanelSection, { title: t("cores_title"), children: rows }, "cores"));
        }

        // limits: fixed, or the ceilings / floor the automatic parts work within
        const lims = [];
        state.policies.forEach((p, i) => {
            lims.push(h(FreqSlider, {
                label: `${clusterLabel(state.policies, i)} (${cpusText(p.cpus)})${cpuAuto ? t("ceil_suffix") : ""}`,
                freqs: p.freqs, value: cfg.cpu?.[String(p.id)] ?? p.max, toMhz: khzToMhz,
                onChange: (khz) => save({ cpu: { ...(cfg.cpu || {}), [String(p.id)]: khz } }),
            }, `cpu${p.id}`));
        });
        if (state.gpu) {
            const gmax = cfg.gpu_max ?? state.gpu.max;
            const gmin = Math.min(cfg.gpu_min ?? state.gpu.min, gmax);
            lims.push(h(FreqSlider, {
                label: gpuAuto ? t("gpu_ceil") : t("gpu_max"), freqs: state.gpu.freqs, value: gmax, toMhz: mhz,
                onChange: (hz) => save({ gpu_max: hz, gpu_min: Math.min(gmin, hz) }),
            }, "gmax"));
            lims.push(h(FreqSlider, {
                label: gpuAuto ? t("gpu_floor") : t("gpu_min"), freqs: state.gpu.freqs, value: gmin, toMhz: mhz,
                onChange: (hz) => save({ gpu_min: Math.min(hz, gmax) }),
            }, "gmin"));
            if (state.gpu.governor === "userspace") {
                lims.push(h(Row, { children: h(Note, { warn: true, children: t("note_userspace") }) }, "gpunote"));
            }
        }
        const learned = cfg.fps_learned && cfg.fps_learned.v === 3 && cfg.fps_learned.target === target ? cfg.fps_learned : null;
        if (cpuAuto && learned) {
            const cpuL = state.policies.map((p) => khzToMhz(learned.cpu?.[String(p.id)] || 0)).join(" / ");
            lims.push(h(Row, { children: h(DFL.ButtonItem, {
                layout: "below",
                description: t(learned.margin === undefined ? "learned" : "usually", cpuL),
                onClick: () => call("forget_learned", game.appid).then((s) => { lastJson.current = JSON.stringify(s); setState(s); setDraft(null); }).catch((e) => setError(String(e))),
                children: t("forget"),
            }) }, "forget"));
        }
        sections.push(h(DFL.PanelSection, { title: cpuAuto || gpuAuto ? t("limits_auto") : t("limits"), children: lims }, "limits"));
    }
    else {
        sections.push(h(DFL.PanelSection, { title: game.name, children: main }, "game"));
    }

    sections.push(upEnd);
    if (error) sections.push(h(DFL.PanelSection, { children: h(Row, { children: h(Note, { warn: true, children: t("error", error) }) }) }, "err"));
    return hs(SP_JSX.Fragment, { children: sections });
}

let limitTimer = null;
const index = () => {
    if (limitTimer) clearInterval(limitTimer);
    watchSteamProfile();
    limitTimer = setInterval(limitTick, 3000);
    return plugin();
};
const plugin = () => ({
    name: "Aparejo",
    titleView: h("div", { className: DFL.staticClasses?.Title, children: "Aparejo" }),
    content: h(Content, {}),
    icon: hs("svg", { xmlns: "http://www.w3.org/2000/svg", width: "24", height: "24", viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: "2", strokeLinecap: "round", strokeLinejoin: "round", children: [h("path", { d: "M13 2 3 14h9l-1 8 10-12h-9l1-8z" })] }),
    onDismount() {
        if (limitTimer) { clearInterval(limitTimer); limitTimer = null; }
        try { steamLimit(0); } catch (e) { }
        try { steamProfile.reg?.unregister(); } catch (e) { }
    },
});

export { index as default };
