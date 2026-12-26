/* Plan2Photo™ kid-safety guard for Render Studio Page 1 (B42). Generated from kid-safe.js and services/kid_safe.py; the tests fail if they drift. */
(function () {
  'use strict';
  var STRONG = /(^|[^a-z])(selfies?|portraits?|headshots?|mugshots?|faces?|persons?|people|school ?(photo|picture|pic)s?|class ?(photo|picture)s?|retratos?|caras?|rostros?|personas?|gente)([^a-z]|$)/;
  var WEAK = /(^|[^a-z])(child|children|childs|kids?|boys?|girls?|bab(y|ies)|babys|toddlers?|infants?|newborns?|sons?|daughters?|grand(son|daughter|child|kid|children|kids)s?|nephews?|nieces?|ninos?|ninas?|bebes?|hij[oa]s?|niet[oa]s?)([^a-z]|$)/;
  var SAFE = /(^|[^a-z])(drawings?|art|arts|artworks?|paintings?|crayons?|sketch(es)?|doodles?|crafts?|rooms?|bedrooms?|nurser(y|ies)|playrooms?|beds?|cribs?|desks?|closets?|toys?|teddy|teddies|bears?|plush(ies)?|stuffed|dolls?|legos?|blocks?|dogs?|cats?|pets?|pupp(y|ies)|kittens?|treehouses?|forts?|castles?|dibujos?|arte|pinturas?|cuartos?|habitacion(es)?|dormitorios?|juguetes?|peluches?|osos?|perr[oa]s?|gat[oa]s?|mascotas?)([^a-z]|$)/;
  var ANIMAL = /(^|[^a-z])(toys?|teddy|teddies|bears?|plush(ies)?|stuffed|dolls?|dogs?|cats?|pets?|pupp(y|ies)|kittens?|juguetes?|peluches?|osos?|perr[oa]s?|gat[oa]s?|mascotas?)([^a-z]|$)/;
  var TOGETHER = /(^| )(and|with|holding|hugging|playing|y|con)( |$)/;
  function nameFlagged(name) {
    var n = String(name || '').slice(0, 300).replace(/\.[a-z0-9]{2,5}$/i, '').replace(/([a-z])([A-Z])/g, '$1 $2').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^a-z]+/g, ' ').trim();
    if (!n) return false;
    var weak = WEAK.test(n);
    if (STRONG.test(n)) return weak || !ANIMAL.test(n);
    return weak && (!SAFE.test(n) || TOGETHER.test(n));
  }
  var FACE_TAG = /mwg-rs:Type(="|>)Face|PersonInImage|PersonDisplayName|MPReg:/;
  function metaFlagged(file) {
    return file.slice(0, 262144).arrayBuffer().then(function (b) { return FACE_TAG.test(new TextDecoder('latin1').decode(b)); });
  }
  window.P2PKidGuard = { nameFlagged: nameFlagged, metaFlagged: metaFlagged, REASON: {"unconfirmed": "Please check the safety box first, so we know there are no children or other people in the picture.", "name": "The name of this file suggests it may show a child or another person. If it is artwork, a pet, a toy, or a room, please rename the file and try again.", "metadata": "This picture carries a face or person tag, so we cannot accept it. Please choose a picture of artwork, a pet, a toy, or a room."} };
})();
