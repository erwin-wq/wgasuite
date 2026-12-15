const UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ";
const LOWER = "abcdefghijkmnopqrstuvwxyz";
const DIGITS = "23456789";
const SYMBOLS = "!@#$%&*+-=?";
const ALPHABET = `${UPPER}${LOWER}${DIGITS}${SYMBOLS}`;

function secureIndex(length: number): number {
  const maximum = 0x1_0000_0000;
  const cutoff = maximum - (maximum % length);
  const value = new Uint32Array(1);
  do {
    crypto.getRandomValues(value);
  } while (value[0] >= cutoff);
  return value[0] % length;
}

function oneFrom(alphabet: string): string {
  return alphabet[secureIndex(alphabet.length)];
}

export function generateWorkspacePassword(length = 24): string {
  if (!Number.isInteger(length) || length < 12 || length > 100) {
    throw new Error("Generated password length must be between 12 and 100 characters.");
  }
  const characters = [oneFrom(UPPER), oneFrom(LOWER), oneFrom(DIGITS), oneFrom(SYMBOLS)];
  while (characters.length < length) characters.push(oneFrom(ALPHABET));
  for (let index = characters.length - 1; index > 0; index -= 1) {
    const swap = secureIndex(index + 1);
    [characters[index], characters[swap]] = [characters[swap], characters[index]];
  }
  return characters.join("");
}
