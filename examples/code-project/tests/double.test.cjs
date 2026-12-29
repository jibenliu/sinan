const assert = require("node:assert/strict");
const test = require("node:test");
const { double } = require("../src/double.js");

test("positive", () => assert.equal(double(2), 4));
test("zero", () => assert.equal(double(0), 0));
test("negative", () => assert.equal(double(-3), -6));
