const menu = document.querySelector('#menu');
const links = document.querySelector('#links');
function showMenu(open) {
  menu.setAttribute('aria-expanded', String(open));
  links.classList.toggle('open', open);
}
menu.onclick = () => showMenu(!links.classList.contains('open'));
document.addEventListener('click', event => {
  if (!menu.contains(event.target)) showMenu(false);
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && links.classList.contains('open')) {
    showMenu(false);
    menu.focus();
  }
});
const platforms = document.querySelector('dialog');
document.querySelector('#more').onclick = () => platforms.showModal();
platforms.onclick = event => {
  if (event.target === platforms && !platforms.matches(':hover')) platforms.close();
};

// Decorative timeline, independent of any member recording.
const wave = document.querySelector('#spectrum');
for (let x = 0; x < 800; x += 5) {
  const bar = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  const envelope = Math.abs(Math.sin(x / 41) * Math.cos(x / 24));
  const height = 2 + (7 + 32 * envelope) * (0.25 + 0.75 * Math.abs(Math.sin(103 * x + 1)));
  bar.setAttribute('d', `M${x} ${48 - height}v${height * 2}`);
  bar.setAttribute('stroke', x < 480 ? '#bd94ff' : '#e0d5ff');
  if (x > 480) bar.setAttribute('opacity', '.5');
  wave.append(bar);
}
