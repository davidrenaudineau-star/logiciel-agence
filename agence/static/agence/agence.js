// Deux petits gestes, et l'écran marche aussi sans eux.

// 1. Cocher : le cercle se remplit, la carte s'efface, puis la tâche est enregistrée.
document.querySelectorAll(".js-cocher").forEach(function (formulaire) {
  formulaire.addEventListener("submit", function (evenement) {
    if (formulaire.dataset.parti) return;
    evenement.preventDefault();
    formulaire.dataset.parti = "1";
    formulaire.querySelector("button").classList.add("fait");
    if (!formulaire.closest(".carte")) { formulaire.submit(); return; }
    var carte = formulaire.closest(".carte");
    setTimeout(function () { carte.classList.add("part"); }, 250);
    setTimeout(function () { formulaire.submit(); }, 450);
  });
});

// 2. Nouvelle demande : l'adresse de la maison ne sert que pour une estimation.
var choix = document.querySelectorAll('input[name="objet"]');
function montrerAdresse() {
  var estimation = document.querySelector('input[name="objet"]:checked');
  document.querySelectorAll(".pour-estimation").forEach(function (champ) {
    champ.classList.toggle("masque", !estimation || estimation.value !== "estimation");
  });
  document.querySelectorAll(".pour-visite").forEach(function (champ) {
    champ.classList.toggle("masque", !estimation || estimation.value !== "visite");
  });
}
choix.forEach(function (bouton) { bouton.addEventListener("change", montrerAdresse); });
if (choix.length) montrerAdresse();

// 3. Un seul envoi par formulaire de saisie, même si le doigt appuie deux fois.
document.querySelectorAll("form.saisie").forEach(function (formulaire) {
  formulaire.addEventListener("submit", function (evenement) {
    if (formulaire.dataset.parti) { evenement.preventDefault(); return; }
    formulaire.dataset.parti = "1";
  });
});

// 4. Après un appel : la date ne sert que s'il y a une suite.
var suites = document.querySelectorAll('input[name="suite"]');
function montrerDate() {
  var choisie = document.querySelector('input[name="suite"]:checked');
  document.querySelectorAll(".pour-date").forEach(function (champ) {
    champ.classList.toggle("masque", !choisie || choisie.value === "sans_suite");
  });
}
suites.forEach(function (bouton) { bouton.addEventListener("change", montrerDate); });
if (suites.length) montrerDate();

// 5. Dossier d'estimation : l'enregistrer en PDF passe par l'impression du téléphone.
document.querySelectorAll(".js-imprimer").forEach(function (bouton) {
  bouton.addEventListener("click", function () { window.print(); });
});

// 6. Dépôt d'une pièce : un bouton en français, et les noms des fichiers choisis.
document.querySelectorAll(".depot").forEach(function (depot) {
  var champ = depot.querySelector('input[type="file"]');
  var bouton = depot.querySelector(".depot__bouton");
  var noms = depot.querySelector(".depot__noms");
  if (!champ || !bouton || !noms) return;
  champ.classList.add("hors-vue");
  bouton.hidden = false;
  champ.addEventListener("change", function () {
    var liste = Array.prototype.map.call(champ.files, function (fichier) { return fichier.name; });
    noms.textContent = liste.length > 3 ? liste.length + " fichiers choisis" : liste.join(", ");
    noms.hidden = !liste.length;
    bouton.textContent = liste.length ? "Changer de fichiers" : "Choisir les fichiers";
  });
});

// 7. Une date se tape au pavé numérique : les barres se placent seules.
document.querySelectorAll(".js-date").forEach(function (champ) {
  champ.addEventListener("input", function (evenement) {
    if (evenement.inputType && evenement.inputType.indexOf("delete") === 0) return;
    var chiffres = champ.value.replace(/\D/g, "").slice(0, 8);
    champ.value = chiffres.length > 4 ? chiffres.slice(0, 2) + "/" + chiffres.slice(2, 4) + "/" + chiffres.slice(4)
      : chiffres.length > 2 ? chiffres.slice(0, 2) + "/" + chiffres.slice(2) : chiffres;
  });
});

// 8. Copier un texte préparé (l'annonce complète, à coller sur un site).
document.querySelectorAll(".js-copier").forEach(function (bouton) {
  bouton.addEventListener("click", function () {
    var texte = bouton.getAttribute("data-texte"), avant = bouton.textContent;
    var fini = function () { bouton.textContent = bouton.getAttribute("data-fait") || "Copié"; setTimeout(function () { bouton.textContent = avant; }, 2500); };
    if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(texte).then(fini, function () {}); return; }
    var zone = document.createElement("textarea"); zone.value = texte; document.body.appendChild(zone); zone.select();
    try { document.execCommand("copy"); fini(); } catch (e) { /* le texte reste lisible dans l'aperçu */ }
    zone.remove();
  });
});

// 9. Un champ de texte qui grandit avec ce qu'on écrit (là où le navigateur ne le fait pas seul), et son compteur.
document.querySelectorAll("textarea.js-grandit").forEach(function (zone) {
  var seul = window.CSS && CSS.supports && CSS.supports("field-sizing", "content");
  var compte = document.querySelector('.js-compte[data-pour="' + zone.id + '"]');
  var minimum = parseInt(zone.getAttribute("data-minimum") || "0", 10), maximum = zone.maxLength;
  var ajuster = function () {
    if (!seul) { zone.style.height = "auto"; zone.style.height = (zone.scrollHeight + 2) + "px"; }
    if (!compte) { return; }
    var n = zone.value.replace(/\r\n/g, "\n").trim().length;
    compte.textContent = minimum && n < minimum ? n + " sur " + minimum + " au moins" : n + " sur " + maximum;
    compte.classList.toggle("js-compte--court", !!minimum && n < minimum);
  };
  zone.addEventListener("input", ajuster); ajuster();
});

// Constat de la maison : les photos partent dès qu'elles sont choisies, sans second geste.
document.querySelectorAll(".js-envoi-direct").forEach(function (formulaire) {
  var champ = formulaire.querySelector('input[type="file"]');
  if (!champ) { return; }
  formulaire.classList.add("zone--js");
  champ.addEventListener("change", function () {
    if (!champ.files || !champ.files.length) { return; }
    formulaire.classList.add("zone--envoi");
    var libelle = formulaire.querySelector(".zone__ajout");
    if (libelle) { libelle.textContent = "Envoi de " + champ.files.length + (champ.files.length > 1 ? " fichiers…" : " fichier…"); }
    formulaire.submit();
  });
});

// Constat de la maison : le lieu d'une vue se note en quittant le champ, sans recharger l'écran.
document.querySelectorAll(".js-lieu").forEach(function (formulaire) {
  var champ = formulaire.querySelector('input[name="legende"]');
  var bouton = formulaire.querySelector("button");
  if (!champ || !bouton || !window.fetch) { return; }
  var garde = champ.value;
  function noter(evenement) {
    if (evenement) { evenement.preventDefault(); }
    if (champ.value === garde) { return; }
    var envoi = champ.value;
    fetch(window.location.href.split("#")[0], {method: "POST", body: new FormData(formulaire),
      headers: {"X-Requested-With": "fetch"}, credentials: "same-origin"})
      .then(function (reponse) {
        if (!reponse.ok || reponse.redirected) { throw new Error("refus"); }
        return reponse.json();
      })
      .then(function (donnees) {
        if (!donnees || donnees.fait !== true) { throw new Error("refus"); }
        garde = envoi;
        champ.classList.remove("vues__lieu--attendu");
        bouton.textContent = "Noté";
        bouton.classList.add("fait");
      })
      .catch(function () { bouton.textContent = "Non noté"; bouton.classList.remove("fait"); champ.classList.add("vues__lieu--attendu"); });
  }
  champ.addEventListener("change", function () { noter(); });
  champ.addEventListener("input", function () { bouton.textContent = "OK"; bouton.classList.remove("fait"); });
  formulaire.addEventListener("submit", noter);
});

// État des lieux : dans une pièce, chaque état touché s'enregistre seul, et les photos partent dès qu'elles sont choisies.
document.querySelectorAll(".js-piece").forEach(function (formulaire) {
  var champ = formulaire.querySelector('input[type="file"]');
  var etat = formulaire.querySelector(".js-piece-etat");
  var bouton = formulaire.querySelector(".js-piece-rien");
  formulaire.classList.add("zone--js");
  function geste(valeur) {
    var donnees = new FormData(formulaire);
    donnees.delete("fichier");
    donnees.set("action", valeur);
    return donnees;
  }
  if (champ) {
    champ.addEventListener("change", function () {
      if (!champ.files || !champ.files.length) { return; }
      var cache = document.createElement("input");
      cache.type = "hidden"; cache.name = "action"; cache.value = "photo";
      formulaire.appendChild(cache);
      var libelle = document.querySelector(".piece-ajout");
      if (libelle) { libelle.textContent = "Envoi de " + champ.files.length + (champ.files.length > 1 ? " fichiers…" : " fichier…"); }
      formulaire.submit();
    });
  }
  if (!window.fetch) { return; }
  var attente = null;
  function garder() {
    if (bouton && formulaire.querySelector(".etats input:checked")) {  // un état est dit : le bouton enregistre, il n'affirme plus « rien »
      bouton.value = "regler"; bouton.textContent = bouton.getAttribute("data-dit");
    }
    clearTimeout(attente);
    attente = setTimeout(function () {
      if (etat) { etat.textContent = "Enregistrement…"; }
      fetch(window.location.href.split("#")[0], {method: "POST", body: geste("brouillon"),
        headers: {"X-Requested-With": "fetch"}, credentials: "same-origin"})
        .then(function (reponse) {
          if (!reponse.ok || reponse.redirected) { throw new Error("refus"); }
          if (etat) { etat.textContent = "Enregistré"; }
        })
        .catch(function () { if (etat) { etat.textContent = "Pas enregistré : touchez le bouton en bas avant de quitter la pièce."; } });
    }, 500);
  }
  formulaire.querySelectorAll(".etats input").forEach(function (radio) {
    var coche = radio.checked;  // toucher de nouveau un état déjà choisi l'efface
    radio.addEventListener("click", function () {
      if (coche) { radio.checked = false; coche = false; garder(); return; }
      formulaire.querySelectorAll('input[name="' + radio.name + '"]').forEach(function (autre) { autre.dispatchEvent(new Event("autre")); });
      coche = true;
    });
    radio.addEventListener("autre", function () { coche = false; });
    radio.addEventListener("change", function () {
      garder();
      if (radio.hasAttribute("data-dire")) {
        var remarque = radio.closest(".element").querySelector(".element__remarque textarea");
        var libelle = radio.closest(".element").querySelector(".element__remarque label");
        if (libelle) { libelle.textContent = radio.value === "declare" ? "Ce que dit le vendeur" : radio.value === "justifie" ? "Quel justificatif, de quelle date" : "Ce que vous voyez, et où"; }
        if (remarque && !remarque.value) { remarque.focus(); }
      }
    });
  });
  formulaire.querySelectorAll("textarea").forEach(function (texte) {
    texte.addEventListener("change", garder);
  });
});

// Constat scellé : une signature tracée au doigt, envoyée en points dans un cadre de 1000 sur 400.
document.querySelectorAll(".js-signer").forEach(function (formulaire) {
  var toile = formulaire.querySelector("canvas");
  if (!toile || !toile.getContext || !window.PointerEvent) { return; }
  formulaire.hidden = false;
  var dessin = toile.getContext("2d"), traits = [], trait = null;
  var champ = formulaire.querySelector('input[name="trace"]');
  var phrase = formulaire.querySelector(".js-signer-phrase");
  dessin.lineWidth = 7; dessin.lineCap = "round"; dessin.lineJoin = "round"; dessin.strokeStyle = "#14203A";
  function ou(evenement) {
    var cadre = toile.getBoundingClientRect();
    return [Math.max(0, Math.min(1000, Math.round((evenement.clientX - cadre.left) * 1000 / cadre.width))),
            Math.max(0, Math.min(400, Math.round((evenement.clientY - cadre.top) * 400 / cadre.height)))];
  }
  toile.addEventListener("pointerdown", function (evenement) {
    evenement.preventDefault(); toile.setPointerCapture(evenement.pointerId);
    if (traits.length >= 80) { return; }  // au-delà, le tracé n'est plus une signature
    trait = [ou(evenement)]; traits.push(trait); formulaire.classList.add("signer--trace");
  });
  toile.addEventListener("pointermove", function (evenement) {
    if (!trait) { return; }
    var point = ou(evenement), avant = trait[trait.length - 1];
    if (Math.abs(point[0] - avant[0]) + Math.abs(point[1] - avant[1]) < 6 || trait.length > 600) { return; }
    dessin.beginPath(); dessin.moveTo(avant[0], avant[1]); dessin.lineTo(point[0], point[1]); dessin.stroke();
    trait.push(point);
  });
  ["pointerup", "pointercancel"].forEach(function (nom) { toile.addEventListener(nom, function () { trait = null; }); });
  formulaire.querySelector(".js-signer-effacer").addEventListener("click", function () {
    traits = []; dessin.clearRect(0, 0, 1000, 400); formulaire.classList.remove("signer--trace");
  });
  function dire() {
    var role = formulaire.querySelector('input[name="role"]:checked');
    if (phrase) { phrase.textContent = role ? "« " + role.getAttribute("data-phrase") + " »" : ""; }
    var portee = formulaire.querySelector(".js-signer-portee");
    if (portee && role) { portee.textContent = role.getAttribute("data-portee"); portee.hidden = !portee.textContent; }
  }
  formulaire.querySelectorAll('input[name="role"]').forEach(function (role) { role.addEventListener("change", dire); });
  dire();
  formulaire.addEventListener("submit", function () { champ.value = JSON.stringify(traits); });
});
