"""Async factory_boy support for the Django async ORM.

Adapted from https://gist.github.com/Andrew-Chen-Wang/59d784496c63ee65714b926d6945b4c6
for factory-boy 3.3:

- ``await XFactory.create(**kwargs)`` builds the full ``SubFactory`` graph with
  ``acreate`` / ``aget_or_create``.
- ``XFactory(**kwargs)`` stays synchronous (via ``async_to_sync``) so tests
  that have not moved to ``async def`` keep working. Calling it inside a
  running event loop raises, which is the signal to ``await .create()``.
"""

import inspect
from typing import Any, cast

import factory
from asgiref.sync import async_to_sync
from django.db import IntegrityError
from factory import enums, errors
from factory.base import FactoryMetaClass
from factory.builder import BuildStep, Resolver, StepBuilder, parse_declarations


def _use_postgeneration_results(self, step, instance, results):
    return self.factory._after_postgeneration(
        instance,
        create=step.builder.strategy == enums.CREATE_STRATEGY,
        results=results,
    )


factory.base.FactoryOptions.use_postgeneration_results = _use_postgeneration_results


class AsyncFactoryMetaClass(FactoryMetaClass):
    def __call__(cls, **kwargs):
        meta = cast(Any, cls)._meta
        if meta.strategy == enums.BUILD_STRATEGY:
            return async_to_sync(cast(Any, cls).build)(**kwargs)
        if meta.strategy == enums.CREATE_STRATEGY:
            return async_to_sync(cast(Any, cls).create)(**kwargs)

        return super().__call__(**kwargs)


class AsyncFactory(factory.django.DjangoModelFactory, metaclass=AsyncFactoryMetaClass):
    # factory-boy >= 3.3 consumes Meta during class creation; options inherit
    # without subclassing it.
    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]
        abstract = True

    @classmethod
    async def _generate(cls, strategy, params):
        meta = cast(Any, cls)._meta
        if meta.abstract:
            raise errors.FactoryError(
                f"Cannot generate instances of abstract factory {cls.__name__}; "
                f"Ensure {cls.__name__}.Meta.model is set and "
                f"{cls.__name__}.Meta.abstract is either not set or False."
            )

        cls._original_params = params
        step = AsyncStepBuilder(meta, params, strategy)

        return await step.build()

    @classmethod
    async def _get_or_create(cls, model_class, *args, **kwargs):
        manager = cls._get_manager(model_class)
        meta = cast(Any, cls)._meta
        django_get_or_create: tuple[str, ...] = meta.django_get_or_create

        assert "defaults" not in django_get_or_create, (
            "'defaults' is a reserved keyword for get_or_create "
            f"(in {cls}._meta.django_get_or_create={django_get_or_create!r})"
        )

        key_fields = {}
        for field in django_get_or_create:
            if field not in kwargs:
                raise errors.FactoryError(
                    "django_get_or_create - Unable to find initialization value "
                    f"for '{field}' in factory {cls.__name__}"
                )

            key_fields[field] = kwargs.pop(field)

        key_fields["defaults"] = kwargs

        try:
            instance, _created = await manager.aget_or_create(*args, **key_fields)
        except IntegrityError as e:
            get_or_create_params = {
                lookup: value
                for lookup, value in (cls._original_params or {}).items()
                if lookup in django_get_or_create
            }
            if not get_or_create_params:
                raise e

            try:
                instance = await manager.aget(**get_or_create_params)
            except manager.model.DoesNotExist:
                raise e from None

        return instance

    @classmethod
    async def _create(cls, model_class, *args, **kwargs):
        meta = cast(Any, cls)._meta
        if meta.django_get_or_create:
            return await cls._get_or_create(model_class, *args, **kwargs)

        manager = cls._get_manager(model_class)
        return await manager.acreate(*args, **kwargs)

    @classmethod
    async def create(cls, **kwargs):
        return await cls._generate(enums.CREATE_STRATEGY, kwargs)

    @classmethod
    async def build(cls, **kwargs):
        return await cls._generate(enums.BUILD_STRATEGY, kwargs)

    @classmethod
    async def create_batch(cls, size, **kwargs):  # type: ignore[override]
        return [await cls.create(**kwargs) for _ in range(size)]

    @classmethod
    async def build_batch(cls, size, **kwargs):  # type: ignore[override]
        return [await cls.build(**kwargs) for _ in range(size)]

    @classmethod
    async def _after_postgeneration(cls, instance, create, results=None):  # type: ignore[override]
        meta = cast(Any, cls)._meta
        if create and results and not meta.skip_postgeneration_save:
            await instance.asave()


class AsyncBuildStep(BuildStep):
    async def resolve(self, declarations):  # type: ignore[override]
        self.stub = Resolver(
            declarations=declarations,
            step=self,
            sequence=self.sequence,
        )

        values = self.stub._Resolver__values
        for field_name in declarations:
            value = getattr(self.stub, field_name)
            if inspect.isawaitable(value):
                value = await value
                # SelfAttribute("..x") in a later SubFactory reads this cache;
                # it must hold the instance, not the spent coroutine.
                values[field_name] = value

            self.attributes[field_name] = value


class AsyncStepBuilder(StepBuilder):
    async def build(self, parent_step=None, force_sequence=None):
        pre, post = parse_declarations(
            self.extras,
            base_pre=self.factory_meta.pre_declarations,
            base_post=self.factory_meta.post_declarations,
        )

        if force_sequence is not None:
            sequence = force_sequence
        elif self.force_init_sequence is not None:
            sequence = self.force_init_sequence
        else:
            sequence = self.factory_meta.next_sequence()

        step = AsyncBuildStep(builder=self, sequence=sequence, parent_step=parent_step)
        await step.resolve(pre)

        args, kwargs = self.factory_meta.prepare_arguments(step.attributes)

        instance = self.factory_meta.instantiate(step=step, args=args, kwargs=kwargs)
        if inspect.isawaitable(instance):
            instance = await instance

        postgen_results = {}
        for declaration_name in post.sorted():
            declaration = post[declaration_name]
            result = declaration.declaration.evaluate_post(
                instance=instance,
                step=step,
                overrides=declaration.context,
            )
            if inspect.isawaitable(result):
                result = await result

            postgen_results[declaration_name] = result

        postgen = self.factory_meta.use_postgeneration_results(
            instance=instance,
            step=step,
            results=postgen_results,
        )
        if inspect.isawaitable(postgen):
            await postgen

        return instance
