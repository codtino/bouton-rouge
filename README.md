# Bouton rouge

- `index.html` : le site avec le bouton rouge et le compteur — https://codtino.github.io/bouton-rouge/
- `bot_clic.pyw` : un bot (Windows, Python sans rien à installer) qui, à l'heure choisie, ouvre un site puis exécute une liste de tâches.

## Utiliser le bot

1. Lance `bot_clic.pyw` (raccourci « Bot clic » sur le Bureau, ou `pyw bot_clic.pyw`).
2. Choisis le site à ouvrir et l'heure.
3. Construis la liste des tâches, exécutées dans l'ordre :
   - **+ Bouton** : clique sur un bouton, lien, onglet ou champ du site ouvert dans Chrome, choisi dans la liste des boutons de la page (il est retrouvé par son nom, même s'il a bougé ou si ses chiffres ont changé). S'il n'est pas à l'écran, le bot fait défiler la liste à la molette et tourne les pages (← →) pour le chercher, et vérifie avant de cliquer que rien ne le cache ;
   - **+ Chercher** : scanne l'écran (reconnaissance de texte de Windows), trouve un texte et garde sa position sous un nom, ex. `[position1]` ;
   - **+ Clic** : un clic (ou plusieurs) sur une position trouvée par « Chercher » (avec un décalage possible) ou à une position fixe choisie sur l'écran ;
   - **+ Texte** : écrit un texte là où se trouve le curseur (mets un clic sur la zone de texte avant) ;
   - **+ Touche** : Entrée, Tab, Échap, flèches, Ctrl+A, Ctrl+V…
   - **+ Attente** : patiente quelques secondes (le temps qu'une page charge) ;
   - **+ Boucle** : répète des tâches N fois, ou sans fin. Sélectionne d'abord les tâches à répéter (clique et glisse dans la liste), puis « + Boucle » les entoure. Dans le réglage d'une tâche, « Dans une boucle » permet de ne la faire qu'à certains tours (ex. à partir du tour 1, 2 fois).
4. **Tester maintenant** pour vérifier, puis **▶ Activer le bot**. Laisse la fenêtre ouverte (réduite si tu veux).

Double-clic sur une tâche pour la modifier ; ▲ / ▼ pour changer l'ordre.
Dans « + Bouton », clique et glisse dans la liste (ou Ctrl+clic) pour ajouter plusieurs boutons d'un coup :
à la suite, ou comme **une seule tâche qui change à chaque tour de boucle** (1er bouton au tour 1, 2e au tour 2…).
Même chose pour « + Texte » : coche « un texte différent à chaque tour » et mets une ligne par tour.
Une boucle peut faire « un tour par valeur » : autant de tours que de boutons ou de lignes qui changent.
**Messages d'attente du site** : pendant l'exécution, le bot lit les textes de la page toutes les ~2 s. S'il voit une des phrases surveillées (« quelques secondes », « patientez »…), il se met en pause et reprend quelques secondes après la disparition du message. « Tester sur la page… » montre si le message est détecté.

**Vérification anti-robot** (« On vérifie que tu es bien humain », captcha…) : le bot s'arrête complètement et te prévient. Il ne la contourne pas et ne reprend pas tout seul : c'est à toi de t'en occuper.

Pour arrêter en cours de route : mets la souris dans un coin de l'écran.
