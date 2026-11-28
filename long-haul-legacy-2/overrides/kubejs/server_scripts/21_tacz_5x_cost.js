// Long Haul Legacy 2.0: 5x material cost for TaCZ 3x3 crafting-table recipes
// (gun_smith_table_crafting recipes are scaled 5x by TaczRecipeCostMixin in longhaul-runtime).
ServerEvents.recipes(function (event) {
  if (typeof Platform === 'undefined' || !Platform.isLoaded || !Platform.isLoaded('tacz')) return;

  // 1. Gun Smith Table: was 3 logs + 4 iron ingots + 1 iron block (13 iron) -> 7 iron blocks (63 iron) + 2 logs (~5x)
  event.remove({ id: 'tacz:gun_smith_table' });
  event.shaped('tacz:gun_smith_table', [
    'LBL',
    'BBB',
    'B B'
  ], {
    L: '#minecraft:logs',
    B: '#forge:storage_blocks/iron'
  }).id('longhaul:tacz_gun_smith_table_5x');

  // 2. Ammo Workbench: was 2 copper + 1 iron + 1 ammo_box -> 2 copper blocks + 5 iron blocks + 1 ammo_box
  event.remove({ id: 'tacz:ammo_workbench' });
  event.shaped(Item.of('tacz:workbench_a', '{BlockId:"tacz:ammo_workbench"}'), [
    'CCC',
    'IBI',
    'III'
  ], {
    C: '#forge:storage_blocks/copper',
    I: '#forge:storage_blocks/iron',
    B: 'tacz:ammo_box'
  }).id('longhaul:tacz_ammo_workbench_5x');

  // 3. Attachment Workbench: was 5 glass + 2 iron + 1 redstone torch + 1 chest -> 5 glass + 2 iron blocks + 1 redstone block + 1 chest
  event.remove({ id: 'tacz:attachment_workbench' });
  event.shaped(Item.of('tacz:workbench_c', '{BlockId:"tacz:attachment_workbench"}'), [
    'GCG',
    'G G',
    'IBI'
  ], {
    G: '#forge:glass',
    I: '#forge:storage_blocks/iron',
    C: 'minecraft:redstone_block',
    B: 'minecraft:chest'
  }).id('longhaul:tacz_attachment_workbench_5x');

  // 4. Ammo Boxes (Iron/Gold/Diamond): replace 1 ingot/gem with 1 full block (~9x metal / ~5x total box value) + planks
  event.remove({ id: 'tacz:iron_ammo_box' });
  event.shaped(Item.of('tacz:ammo_box', '{Level:0}'), [
    'PIP',
    'P P',
    'PPP'
  ], {
    I: '#forge:storage_blocks/iron',
    P: '#minecraft:planks'
  }).id('longhaul:tacz_iron_ammo_box_5x');

  event.remove({ id: 'tacz:gold_ammo_box' });
  event.shaped(Item.of('tacz:ammo_box', '{Level:1}'), [
    'PIP',
    'P P',
    'PPP'
  ], {
    I: '#forge:storage_blocks/gold',
    P: '#minecraft:planks'
  }).id('longhaul:tacz_gold_ammo_box_5x');

  event.remove({ id: 'tacz:diamond_ammo_box' });
  event.shaped(Item.of('tacz:ammo_box', '{Level:2}'), [
    'PIP',
    'P P',
    'PPP'
  ], {
    I: '#forge:storage_blocks/diamond',
    P: '#minecraft:planks'
  }).id('longhaul:tacz_diamond_ammo_box_5x');

  // 5. Gun Display Case: was 8 iron ingots + 1 glass -> 4 cases; now 8 iron blocks + 1 glass -> 4 cases (~9x) or 2 cases
  event.remove({ id: 'tacz:gun_display_case' });
  event.shaped('2x tacz:gun_display_case', [
    'III',
    'IGI',
    'III'
  ], {
    I: '#forge:storage_blocks/iron',
    G: '#forge:glass'
  }).id('longhaul:tacz_gun_display_case_5x');

  // 6. Gun Pegboard & Glow Gun Pegboard: was output 9 -> now output 2 (4.5x cost per item)
  event.remove({ id: 'tacz:gun_pegboard' });
  event.shaped('2x tacz:gun_pegboard', [
    'IBI',
    'BTB',
    'IBI'
  ], {
    I: 'minecraft:iron_ingot',
    B: 'minecraft:iron_bars',
    T: 'minecraft:iron_trapdoor'
  }).id('longhaul:tacz_gun_pegboard_5x');

  event.remove({ id: 'tacz:glow_gun_pegboard' });
  event.shaped('2x tacz:glow_gun_pegboard', [
    'IGI',
    'BTB',
    'IGI'
  ], {
    I: 'minecraft:iron_ingot',
    G: 'minecraft:glowstone_dust',
    B: 'minecraft:iron_bars',
    T: 'minecraft:iron_trapdoor'
  }).id('longhaul:tacz_glow_gun_pegboard_5x');

  // 7. Target: was 5 iron ingots + 1 redstone + 1 planks -> 3 iron blocks + 1 redstone block + 1 planks
  event.remove({ id: 'tacz:target' });
  event.shaped('tacz:target', [
    'III',
    'IRI',
    ' P '
  ], {
    I: '#forge:storage_blocks/iron',
    R: 'minecraft:redstone_block',
    P: '#minecraft:planks'
  }).id('longhaul:tacz_target_5x');
});
